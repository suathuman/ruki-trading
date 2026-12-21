"""Kill switch (Bolum 11.7).

Uc tetikleyici:
  1. Manuel   : scripts/control.py --killswitch
  2. Otomatik : drawdown limiti, feed kopmasi, mutabakat uyusmazligi,
                yakalanmamis exception
  3. Watchdog : ana dongu 60 sn yanitsiz

Tetiklenince sira SABITTIR:
  yeni emir kabul edilmez -> acik emirler iptal -> kaldiracli pozisyonlar
  piyasa emriyle kapatilir -> alarm defterine kritik kayit

Tasarim notu: kill switch tetiklendikten sonra KENDILIGINDEN geri
donmez. Sistemi yeniden acmak insan karari gerektirir; cunku kill
switch'i tetikleyen sey genellikle sistemin kendi durumunu yanlis
bilmesidir ve o durumda otomatik toparlanma tehlikelidir.

KALICILIK (kontrol durum dosyasi):
  Onceden durum yalnizca bellekteydi: cokme/yeniden baslatma yeni bir
  KillSwitch uretir ve sessizce "temiz" acilirdi — yani "kendiliginden
  geri donmez" sozu tutulmuyordu. Simdi `state_path` verilirse
  (uretimde data/control_state.json) durum diske atomik yazilir:
    - trigger: devrede=true + olay, geri cagrimdan ONCE yazilir.
    - yeniden baslatma: devredeyse durum geri yuklenir; geri cagrim
      CAGRILMAZ (acilista otomatik broker eylemi yok), kritik log.
    - bozuk/okunamayan dosya = YALNIZ YENI GIRIS BLOGU ("fail-safe blok"):
      kill switch DEVREYE GIRMEZ, geri cagrim (emir iptali + pozisyon
      tasfiyesi) CALISMAZ, dosya yeniden YAZILMAZ. Elle JSON duzenlerken
      yazim hatasi ya da tek seferlik okuma hatasi defteri tasfiye etmemeli.
      Dosya yeniden okunabilir olunca blok kendiliginden kalkar (gercek bir
      kill degildi). Tasfiye yalniz dosyada ACIK ve GECERLI `engaged: true`
      varsa calisir. Dosya yoksa = temiz.
    - sync(): her tick'te dosyayi okur. scripts/control.py --killswitch
      dosyaya yazar; calisan bot sync ile bunu MANUEL tetikleme olarak
      uygular (emir iptali + pozisyon kapatma). Bir dosyanin devreyi
      kendiliginden ACMASI icin dosyada, devreye giristen YENI tarihli ve
      bos olmayan bir reset notu bulunmasi gerekir (`control.py --reset`).
    - Operator duraklatmasi (--pause/--resume) ayri bir bayraktir;
      reconciler'in otomatik pause()/resume() cagrilari onu degistirmez ve
      o da operatorunkini silmez.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path

from src.utils.timeutils import now_utc

log = logging.getLogger(__name__)


class TriggerSource(str, Enum):
    MANUAL = "manual"
    AUTOMATIC = "automatic"
    WATCHDOG = "watchdog"


class KillReason(str, Enum):
    USER_COMMAND = "user_command"
    DRAWDOWN_LIMIT = "drawdown_limit"
    FEED_LOST = "feed_lost"
    RECONCILE_MISMATCH = "reconcile_mismatch"
    UNCAUGHT_EXCEPTION = "uncaught_exception"
    MAIN_LOOP_STALLED = "main_loop_stalled"
    BROKER_ERROR = "broker_error"


@dataclass(frozen=True)
class KillEvent:
    source: TriggerSource
    reason: KillReason
    message: str
    at: datetime
    context: dict = field(default_factory=dict)

    def __str__(self) -> str:
        return f"[{self.source.value}/{self.reason.value}] {self.message}"


class ControlStateError(Exception):
    """Kontrol durum dosyasi okunamadi / bozuk — GUVENLI TARAF: devrede say."""


def default_state_path() -> Path:
    """Kontrol durum dosyasinin yolu (alerts.default_path ile ayni desen).

    `RUKI_CONTROL_STATE` ile degistirilebilir; testler icin SART (conftest
    autouse fixture'i): aksi halde test paketi gercek data/ dosyasina yazar.
    """
    override = os.environ.get("RUKI_CONTROL_STATE")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[2] / "data" / "control_state.json"


def load_state(path: Path) -> dict:
    """Dosyayi okur. Yok -> {}; bozuk/okunamaz -> ControlStateError."""
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ControlStateError(f"okunamadi: {exc}") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ControlStateError(f"gecersiz JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ControlStateError("kok nesne dict degil")
    for key in ("engaged", "operator_paused"):
        if key in data and not isinstance(data[key], bool):
            raise ControlStateError(f"'{key}' bool degil: {data[key]!r}")
    return data


def write_state(path: Path, data: dict) -> None:
    """Atomik yazim: gecici dosya + os.replace (yarim dosya asla gorunmez)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def consume_rebase_request(
    path: Path | str, handled_at: str, outcome: str, note: str = ""
) -> bool:
    """Islenen (uygulanan/reddedilen) tepe rebase istegini dosyadan TUKETIR.

    Yalniz `rebase_request` ve `rebase_last` anahtarlarina dokunur (diger her
    alan operatorundur); once dosya YENIDEN okunur ve istek hala ayni `at`'a
    sahipse silinir — araya giren yeni bir istek ezilmez. Okunamayan dosyaya
    yazilmaz. Doner: tuketildi mi.
    """
    try:
        data = load_state(Path(path))
    except ControlStateError:
        return False
    req = data.get("rebase_request")
    if not isinstance(req, dict) or req.get("at") != handled_at:
        return False
    data.pop("rebase_request", None)
    data["rebase_last"] = {
        "at": handled_at,
        "outcome": outcome,
        "note": note,
        "handled_at": now_utc().isoformat(),
    }
    write_state(Path(path), data)
    return True


def _parse_dt(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=now_utc().tzinfo)


def _event_to_dict(event: KillEvent) -> dict:
    return {
        "source": event.source.value,
        "reason": event.reason.value,
        "message": event.message,
        "at": event.at.isoformat(),
        "context": event.context,
    }


def _event_from_dict(raw: object) -> KillEvent:
    """Dosyadaki olayi okur; eksik/bozuksa makul bir MANUEL olay uretir."""
    d = raw if isinstance(raw, dict) else {}
    try:
        source = TriggerSource(d.get("source", "manual"))
    except ValueError:
        source = TriggerSource.MANUAL
    try:
        reason = KillReason(d.get("reason", "user_command"))
    except ValueError:
        reason = KillReason.USER_COMMAND
    ctx = d.get("context")
    return KillEvent(
        source,
        reason,
        str(d.get("message") or "kontrol dosyasindan kill switch istegi"),
        _parse_dt(d.get("at")) or now_utc(),
        ctx if isinstance(ctx, dict) else {},
    )


class KillSwitch:
    """Sistemin acil durdurma mekanizmasi."""

    def __init__(
        self,
        on_trigger: Callable[[KillEvent], None] | None = None,
        state_path: Path | str | None = None,
    ) -> None:
        self._engaged = False
        self._event: KillEvent | None = None
        self._paused = False  # reconciler'in OTOMATIK duraklatmasi (bellekte)
        self._operator_paused = False  # operator duraklatmasi (dosyada kalici)
        # Dosya okunamadi / senkron patladi: yalniz yeni giris bloklanir. Kill
        # switch'ten AYRI bayrak: "engaged" yalniz gercek bir kill'i (tasfiye
        # yolunu) temsil eder; reset notu gerektirmez, okunabilirlik donunce kalkar.
        self._fail_safe_reason: str | None = None
        self._last_engaged_at: datetime | None = None
        self._on_trigger = on_trigger
        self._history: list[KillEvent] = []
        self._state_path = Path(state_path) if state_path is not None else None
        if self._state_path is not None:
            self._restore()

    # ---- kalicilik ----

    def _restore(self) -> None:
        """Acilista dosyadaki durumu geri yukler. Geri cagrim CAGRILMAZ."""
        try:
            data = load_state(self._state_path)  # type: ignore[arg-type]
        except ControlStateError as exc:
            self.fail_safe_block(f"kontrol durum dosyasi bozuk/okunamadi ({exc})")
            return
        self._operator_paused = bool(data.get("operator_paused", False))
        self._last_engaged_at = _parse_dt(data.get("last_engaged_at"))
        if data.get("engaged"):
            self._engaged = True
            self._event = _event_from_dict(data.get("event"))
            if self._last_engaged_at is None or self._event.at > self._last_engaged_at:
                self._last_engaged_at = self._event.at
            log.critical(
                "KILL SWITCH ONCEKI OTURUMDAN DEVREDE (acilista geri yuklendi): %s", self._event
            )

    def _persist(self, **overrides: object) -> None:
        """Mevcut durumu yazar. Hata KILL SWITCH'i engellemez, sadece loglanir."""
        if self._state_path is None:
            return
        try:
            try:
                data = load_state(self._state_path)
            except ControlStateError:
                # Gercek bir kill durumunu diske yazmak zorundayiz; ama bozuk
                # icerigi (operatorun yarim duzenlemesi) KAYBETMEYIZ: kopyala.
                self._backup_corrupt()
                data = {}
            data["engaged"] = self._engaged
            # `operator_paused` YAZILMAZ: o alanin tek sahibi operatordur
            # (scripts/control.py). Bot kendi olayini kaydederken bellekteki
            # eski degeri yazarsa, araya giren bir --pause sessizce silinir.
            data["event"] = _event_to_dict(self._event) if self._event else None
            data.update(overrides)
            write_state(self._state_path, data)
        except Exception:  # noqa: BLE001
            log.exception("kontrol durum dosyasi yazilamadi: %s", self._state_path)

    def _backup_corrupt(self) -> None:
        path = self._state_path
        if path is None or not path.exists():
            return
        try:
            bak = path.with_name(f"{path.name}.corrupt-{time.time_ns()}")
            shutil.copy2(path, bak)
            log.critical("bozuk kontrol dosyasi uzerine yazilmadan once kopyalandi: %s", bak)
        except OSError:
            log.exception("bozuk kontrol dosyasi kopyalanamadi")

    # ---- fail-safe blok (okunamayan dosya) ----

    @property
    def fail_safe_reason(self) -> str | None:
        """Dosya okunamadigi icin yeni giris bloklandiysa sebep; yoksa None."""
        return self._fail_safe_reason

    @property
    def last_engaged_at(self) -> datetime | None:
        """Son devreye girme zamani (reset'ten SONRA da korunur)."""
        return self._last_engaged_at

    def fail_safe_block(self, reason: str) -> None:
        """Yalniz yeni girisi bloklar. Kill switch'i/geri cagrimi TETIKLEMEZ."""
        if self._fail_safe_reason is None:
            log.critical("KONTROL DOSYASI GUVENLI TARAF: yeni giris bloklu, tasfiye YOK: %s", reason)
        self._fail_safe_reason = reason

    def _clear_fail_safe(self) -> None:
        if self._fail_safe_reason is not None:
            log.warning("kontrol dosyasi yeniden okunabilir — fail-safe blok kalkti")
            self._fail_safe_reason = None

    def sync(self) -> None:
        """Dosyayi okur ve calisan sisteme uygular (her tick'te cagrilir).

        - dosya devrede diyor, bellek degil  -> MANUEL tetikleme (geri cagrim calisir)
        - dosya bozuk/okunamaz               -> YALNIZ yeni giris blogu (tasfiye YOK,
          dosya yazilmaz); tekrar okunabilir olunca blok kalkar
        - bellek devrede, dosya degil        -> ACMA, dosya yeniden devrede yazilir;
          tek istisna: dosyada devreye giristen YENI tarihli, bos olmayan reset notu
        - operator duraklatma bayragi dosyadan uygulanir
        """
        if self._state_path is None:
            return
        try:
            data = load_state(self._state_path)
        except ControlStateError as exc:
            self.fail_safe_block(f"kontrol durum dosyasi bozuk/okunamadi ({exc})")
            return
        self._clear_fail_safe()

        if data.get("engaged"):
            if not self._engaged:
                ev = _event_from_dict(data.get("event"))
                self.trigger(TriggerSource.MANUAL, KillReason.USER_COMMAND, ev.message, ev.context)
        elif self._engaged:
            reset = data.get("reset")
            note = reset.get("note") if isinstance(reset, dict) else None
            reset_at = _parse_dt(reset.get("at")) if isinstance(reset, dict) else None
            engaged_at = self._event.at if self._event else None
            if (
                isinstance(note, str)
                and note.strip()
                and reset_at is not None
                and (engaged_at is None or reset_at > engaged_at)
            ):
                self.reset(note)
            else:
                log.critical(
                    "kontrol dosyasi devreyi kapali gosteriyor ama gecerli (yeni, notlu) "
                    "reset yok — kill switch DEVREDE kalir, dosya duzeltiliyor"
                )
                self._persist()

        # operator duraklatmasi (kill switch'ten bagimsiz, otomatik pause'a dokunmaz)
        paused = bool(data.get("operator_paused", False))
        if paused != self._operator_paused:
            log.warning("operator duraklatmasi dosyadan degisti: %s", paused)
            self._operator_paused = paused

    # ---- durum ----

    @property
    def is_engaged(self) -> bool:
        return self._engaged

    @property
    def is_paused(self) -> bool:
        return self._paused or self._operator_paused or self._fail_safe_reason is not None

    @property
    def blocks_new_positions(self) -> bool:
        return self._engaged or self.is_paused

    @property
    def event(self) -> KillEvent | None:
        return self._event

    @property
    def history(self) -> list[KillEvent]:
        return list(self._history)

    # ---- tetikleyiciler ----

    def trigger(
        self,
        source: TriggerSource,
        reason: KillReason,
        message: str,
        context: dict | None = None,
    ) -> KillEvent:
        """Kill switch'i devreye alir. Idempotent: zaten aciksa ilk olay korunur."""
        event = KillEvent(source, reason, message, now_utc(), context or {})
        self._history.append(event)
        if self._engaged:
            log.warning("kill switch zaten devrede, ek olay kaydedildi: %s", event)
            return self._event or event

        self._engaged = True
        self._event = event
        self._last_engaged_at = event.at
        log.critical("KILL SWITCH DEVREDE: %s", event)
        # Diske, geri cagrimdan ONCE: cagrim sirasinda cokulse bile durum kalir.
        self._persist(reset=None, last_engaged_at=event.at.isoformat())
        if self._on_trigger:
            try:
                self._on_trigger(event)
            except Exception:  # noqa: BLE001 — bildirim hatasi durdurmayi engellemez
                log.exception("kill switch geri cagrimi basarisiz")
        return event

    def manual(self, message: str = "elle durdurma") -> KillEvent:
        return self.trigger(TriggerSource.MANUAL, KillReason.USER_COMMAND, message)

    def on_drawdown(self, drawdown_pct: float, limit: float) -> KillEvent:
        return self.trigger(
            TriggerSource.AUTOMATIC,
            KillReason.DRAWDOWN_LIMIT,
            f"drawdown {drawdown_pct:.2%} >= limit {limit:.0%} — tam durus",
            {"drawdown_pct": drawdown_pct, "limit": limit},
        )

    def on_feed_lost(self, feed: str, silence_seconds: float) -> KillEvent:
        return self.trigger(
            TriggerSource.AUTOMATIC,
            KillReason.FEED_LOST,
            f"{feed} beslemesi {silence_seconds:.0f} sn sessiz",
            {"feed": feed, "silence_seconds": silence_seconds},
        )

    def on_reconcile_mismatch(self, detail: str) -> KillEvent:
        return self.trigger(
            TriggerSource.AUTOMATIC,
            KillReason.RECONCILE_MISMATCH,
            f"mutabakat uyusmazligi otomatik duzeltilemedi: {detail}",
            {"detail": detail},
        )

    def on_exception(self, exc: BaseException) -> KillEvent:
        return self.trigger(
            TriggerSource.AUTOMATIC,
            KillReason.UNCAUGHT_EXCEPTION,
            f"yakalanmamis exception: {type(exc).__name__}: {exc}",
            {"exception_type": type(exc).__name__},
        )

    def on_watchdog(self, silence_seconds: float, timeout: float) -> KillEvent:
        return self.trigger(
            TriggerSource.WATCHDOG,
            KillReason.MAIN_LOOP_STALLED,
            f"ana dongu {silence_seconds:.0f} sn yanitsiz (limit {timeout:.0f} sn)",
            {"silence_seconds": silence_seconds, "timeout": timeout},
        )

    # ---- pause / resume (Bolum 19.1) ----

    def pause(self) -> None:
        """Yeni pozisyon durdur, mevcutlar devam."""
        self._paused = True

    def resume(self) -> None:
        """Duraklamayi kaldirir. Kill switch devredeyse ETKISIZDIR."""
        if self._engaged:
            log.warning("kill switch devredeyken resume yok sayildi")
            return
        self._paused = False

    def reset(self, operator_note: str) -> None:
        """MANUEL yeniden baslatma. Otomatik cagrilmasi yasak.

        `operator_note` zorunlu: neyin duzeltildigi yazilmadan sistem
        yeniden acilmaz. Bos not = reset yok.
        """
        if not operator_note.strip():
            raise ValueError("reset icin operator notu zorunlu: ne duzeltildi?")
        log.warning("kill switch elle sifirlandi: %s", operator_note)
        self._engaged = False
        self._paused = False
        self._event = None
        self._persist(reset={"note": operator_note, "at": now_utc().isoformat()})


@dataclass
class Watchdog:
    """Ana dongu nabzi (Bolum 11.7/3, 20.1)."""

    timeout_seconds: float
    last_beat: datetime | None = None

    def beat(self) -> None:
        self.last_beat = now_utc()

    def silence_seconds(self, reference: datetime | None = None) -> float:
        if self.last_beat is None:
            return 0.0
        ref = reference or now_utc()
        return (ref - self.last_beat).total_seconds()

    def is_stalled(self, reference: datetime | None = None) -> bool:
        if self.last_beat is None:
            return False  # hic baslamadiysa takilmis sayilmaz
        return self.silence_seconds(reference) > self.timeout_seconds

    def check(self, kill: KillSwitch, reference: datetime | None = None) -> bool:
        """Takilmayi tespit ederse kill switch'i tetikler."""
        if self.is_stalled(reference):
            kill.on_watchdog(self.silence_seconds(reference), self.timeout_seconds)
            return True
        return False
