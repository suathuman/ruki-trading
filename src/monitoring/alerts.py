"""Alarm defteri — kalici, kanal bagimsiz bildirim kaydi.

NEDEN TELEGRAM'IN YERINE BU:
  Sistem otonom calisir; kullanici sisteme GIRIP kontrol eder. Bu
  akista bir bildirimin "gonderilmis" olmasi yetmez, GORULEBILIR
  olmasi gerekir.

  Telegram bir ANLIK kanaldi: mesaj gider, gorulur ya da gorulmez,
  gecmisi sohbet penceresinde kalir. Log dosyasi da yeterli degil —
  gece 3'te tetiklenen bir kill switch, binlerce satirlik logun
  icinde kaybolur.

  Bu modul alarmlari KALICI ve OKUNDU BILGISI TUTAN bir deftere
  yazar. Kullanici sisteme girdiginde "sen yokken ne oldu" sorusunun
  cevabi tek yerdedir ve okunmamis kritik alarmlar kendini gosterir.

TASARIM KARARLARI:

  1. ALARM KAYBOLMAZ. Yazma hatasi olsa bile log'a duser; bildirim
     kaydi islemi DURDURMAZ ama sessizce de yutulmaz.

  2. OKUNDU BILGISI VARDIR. Kritik bir alarm, insan onu gorup
     onaylayana kadar "bekliyor" kalir. Zaman gecmesi bir alarmi
     cozmez.

  3. TEKRAR BASTIRILIR. Ayni alarm dakikada bir tetikleniyorsa
     defteri doldurmasin diye ayni imzali alarmlar birlestirilir ve
     sayaci artar. Ama SUSTURULMAZ — sayac gorunur kalir.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path

from src.utils.timeutils import DISPLAY_TZ, now_utc

log = logging.getLogger(__name__)

def default_path() -> Path:
    """Alarm defterinin yolu.

    `RUKI_ALERT_LOG` ile degistirilebilir. Bu, testler icin SART:
    aksi halde test paketi gercek deftere yazar ve uretim verisini
    kirletir. (Bu tam olarak yasandi: test kosusu sonrasi defterde
    "3 kritik alarm" gorundu ve hicbiri gercek degildi.)
    """
    import os

    override = os.environ.get("RUKI_ALERT_LOG")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[2] / "data" / "alerts.jsonl"

# Ayni imzali alarm bu sure icinde tekrar gelirse birlestirilir.
DEDUPE_WINDOW = timedelta(minutes=15)


class Severity(str, Enum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"

    @property
    def rank(self) -> int:
        return {"info": 0, "warning": 1, "critical": 2}[self.value]

    @property
    def label(self) -> str:
        return {"info": "BILGI", "warning": "UYARI", "critical": "KRITIK"}[self.value]


@dataclass
class Alert:
    """Tek bir alarm kaydi."""

    ts: datetime
    severity: Severity
    text: str
    source: str = ""
    count: int = 1
    acknowledged: bool = False

    @property
    def needs_attention(self) -> bool:
        """Insanin gormesi gereken, henuz onaylanmamis alarm."""
        return self.severity is Severity.CRITICAL and not self.acknowledged

    @property
    def signature(self) -> str:
        """Tekrar bastirma anahtari."""
        return f"{self.severity.value}|{self.source}|{self.text[:120]}"

    def as_dict(self) -> dict:
        return {
            "ts": self.ts.isoformat(), "severity": self.severity.value,
            "text": self.text, "source": self.source,
            "count": self.count, "acknowledged": self.acknowledged,
        }

    @classmethod
    def from_dict(cls, row: dict) -> Alert:
        return cls(
            ts=datetime.fromisoformat(row["ts"]),
            severity=Severity(row["severity"]),
            text=row["text"], source=row.get("source", ""),
            count=int(row.get("count", 1)),
            acknowledged=bool(row.get("acknowledged", False)),
        )

    def render(self) -> str:
        local = self.ts.astimezone(DISPLAY_TZ).strftime("%d.%m %H:%M")
        # "!" YALNIZCA ilgi bekleyen kritikler icin. Her satira koymak
        # isareti anlamsizlastirir; goz onu filtrelemeyi ogrenir.
        mark = "!" if self.needs_attention else " "
        repeat = f" (x{self.count})" if self.count > 1 else ""
        source = f" [{self.source}]" if self.source else ""
        return f"  {mark} {local} {self.severity.label:<6}{source} {self.text}{repeat}"


class AlertLog:
    """Kalici alarm defteri.

    Orkestratorde `TelegramNotifier` yerine gecer; ayni arayuzu
    (`send` / `warning` / `critical`) sunar ki cagrilan yerler
    degismesin.
    """

    def __init__(self, path: Path | None = None, echo: bool = True) -> None:
        self.path = path or default_path()
        self.echo = echo
        self.sent: list[Alert] = []
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Yazma
    # ------------------------------------------------------------------

    def send(self, text: str, severity: Severity = Severity.INFO,
             source: str = "") -> bool:
        alert = Alert(ts=now_utc(), severity=severity, text=text, source=source)

        if self.echo:
            level = {
                Severity.INFO: logging.INFO,
                Severity.WARNING: logging.WARNING,
                Severity.CRITICAL: logging.CRITICAL,
            }[severity]
            log.log(level, "%s %s", severity.label, text)

        with self._lock:
            self.sent.append(alert)
            merged = self._merge_recent(alert)
            if not merged:
                self._append(alert)
        return True

    def warning(self, text: str, source: str = "") -> bool:
        return self.send(text, Severity.WARNING, source)

    def critical(self, text: str, source: str = "") -> bool:
        return self.send(text, Severity.CRITICAL, source)

    def _merge_recent(self, alert: Alert) -> bool:
        """Ayni alarm yakin zamanda geldiyse sayaci artir.

        Bastirmak DEGIL birlestirmek: sayac gorunur kalir, yani
        "besleme 400 kez koptu" bilgisi kaybolmaz.
        """
        existing = self._read_all()
        if not existing:
            return False
        last = existing[-1]
        if (
            last.signature == alert.signature
            and alert.ts - last.ts <= DEDUPE_WINDOW
            and not last.acknowledged
        ):
            last.count += 1
            last.ts = alert.ts
            self._write_all(existing)
            return True
        return False

    def _append(self, alert: Alert) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(alert.as_dict()) + "\n")
        except OSError as exc:
            # Defter yazilamiyorsa alarm KAYBOLMAZ; log'a duser ve bu
            # durumun kendisi de raporlanir.
            log.error("alarm defterine yazilamadi (%s): %s", self.path, exc)

    # ------------------------------------------------------------------
    # Okuma
    # ------------------------------------------------------------------

    def _read_all(self) -> list[Alert]:
        if not self.path.exists():
            return []
        out: list[Alert] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                out.append(Alert.from_dict(json.loads(line)))
            except (json.JSONDecodeError, KeyError, ValueError):
                continue
        return out

    def _write_all(self, alerts: list[Alert]) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("w", encoding="utf-8") as handle:
                for alert in alerts:
                    handle.write(json.dumps(alert.as_dict()) + "\n")
        except OSError as exc:
            log.error("alarm defteri yazilamadi: %s", exc)

    def recent(self, limit: int = 50, min_severity: Severity = Severity.INFO) -> list[Alert]:
        alerts = [a for a in self._read_all() if a.severity.rank >= min_severity.rank]
        return alerts[-limit:]

    def pending(self) -> list[Alert]:
        """Onaylanmamis KRITIK alarmlar — once bunlar gosterilir."""
        return [a for a in self._read_all() if a.needs_attention]

    def acknowledge_all(self) -> int:
        """Tum kritik alarmlari okundu isaretler.

        Bilerek TOPLU: kullanici sisteme girip baktiginda hepsini
        birden onaylar. Tek tek onaylatmak, gormedigi bir alarmi
        yanlislikla kapatma riski yaratmaz ama pratikte kimse
        yapmaz ve defter surekli kirmizi kalir.
        """
        alerts = self._read_all()
        count = 0
        for alert in alerts:
            if alert.needs_attention:
                alert.acknowledged = True
                count += 1
        if count:
            self._write_all(alerts)
        return count

    def summary(self) -> dict:
        alerts = self._read_all()
        day_ago = now_utc() - timedelta(days=1)
        return {
            "total": len(alerts),
            "pending_critical": sum(1 for a in alerts if a.needs_attention),
            "last_24h": sum(1 for a in alerts if a.ts >= day_ago),
            "last_alert": alerts[-1].ts.isoformat() if alerts else None,
        }

    def render(self, limit: int = 20) -> str:
        pending = self.pending()
        lines = ["=" * 72, "ALARM DEFTERI", "=" * 72, ""]

        if pending:
            lines.append(f"  ONAYLANMAMIS KRITIK ALARM: {len(pending)}")
            lines.append("")
            lines += [a.render() for a in pending]
            lines += ["", "  Onaylamak icin: python scripts/alerts.py --ack", ""]
        else:
            lines.append("  Onaylanmamis kritik alarm yok.")
            lines.append("")

        recent = self.recent(limit)
        if recent:
            lines.append(f"  SON {len(recent)} KAYIT:")
            lines += [a.render() for a in recent]
        lines.append("=" * 72)
        return "\n".join(lines)
