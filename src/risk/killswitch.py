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
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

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


class KillSwitch:
    """Sistemin acil durdurma mekanizmasi."""

    def __init__(self, on_trigger: Callable[[KillEvent], None] | None = None) -> None:
        self._engaged = False
        self._event: KillEvent | None = None
        self._paused = False  # /pause: yeni pozisyon yok ama mevcutlar devam
        self._on_trigger = on_trigger
        self._history: list[KillEvent] = []

    # ---- durum ----

    @property
    def is_engaged(self) -> bool:
        return self._engaged

    @property
    def is_paused(self) -> bool:
        return self._paused

    @property
    def blocks_new_positions(self) -> bool:
        return self._engaged or self._paused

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
        log.critical("KILL SWITCH DEVREDE: %s", event)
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
