"""Calisma zamani metrikleri ve saglik takibi (Bolum 19).

Amac: "sistem calisiyor mu" sorusunu tahmine birakmamak. Her kritik
dongu (tarama, mutabakat, ana dongu) kendi nabzini birakir; watchdog ve
healthcheck bu nabizlari okur.
"""

from __future__ import annotations

import threading
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime

from src.utils.timeutils import now_utc


@dataclass
class Heartbeat:
    name: str
    last_beat: datetime | None = None
    beat_count: int = 0
    max_silence_seconds: float = 300.0

    def beat(self) -> None:
        self.last_beat = now_utc()
        self.beat_count += 1

    def silence_seconds(self, reference: datetime | None = None) -> float:
        if self.last_beat is None:
            return float("inf")
        return ((reference or now_utc()) - self.last_beat).total_seconds()

    def is_healthy(self, reference: datetime | None = None) -> bool:
        return self.silence_seconds(reference) <= self.max_silence_seconds


class MetricsRegistry:
    """Basit sayac / olcum kaydi. Thread-safe.

    Prometheus gibi bir bagimlilik eklenmiyor: sifir maliyet kurali
    (Bolum 3.1) ve 2 OCPU sunucu (Bolum 5.2) icin bu yeterli.
    """

    def __init__(self, window: int = 1000) -> None:
        self._counters: dict[str, int] = defaultdict(int)
        self._gauges: dict[str, float] = {}
        self._samples: dict[str, deque] = defaultdict(lambda: deque(maxlen=window))
        self._heartbeats: dict[str, Heartbeat] = {}
        self._lock = threading.Lock()
        self.started_at = now_utc()

    def increment(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self._counters[name] += amount

    def gauge(self, name: str, value: float) -> None:
        with self._lock:
            self._gauges[name] = value

    def observe(self, name: str, value: float) -> None:
        with self._lock:
            self._samples[name].append(value)

    def heartbeat(self, name: str, max_silence_seconds: float = 300.0) -> Heartbeat:
        with self._lock:
            if name not in self._heartbeats:
                self._heartbeats[name] = Heartbeat(name, max_silence_seconds=max_silence_seconds)
            return self._heartbeats[name]

    def beat(self, name: str, max_silence_seconds: float = 300.0) -> None:
        self.heartbeat(name, max_silence_seconds).beat()

    @property
    def uptime_seconds(self) -> float:
        return (now_utc() - self.started_at).total_seconds()

    def counter(self, name: str) -> int:
        return self._counters.get(name, 0)

    def get_gauge(self, name: str) -> float | None:
        return self._gauges.get(name)

    def mean(self, name: str) -> float | None:
        samples = self._samples.get(name)
        if not samples:
            return None
        return sum(samples) / len(samples)

    def unhealthy_heartbeats(self, reference: datetime | None = None) -> list[Heartbeat]:
        return [hb for hb in self._heartbeats.values() if not hb.is_healthy(reference)]

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "uptime_seconds": round(self.uptime_seconds, 1),
                "counters": dict(self._counters),
                "gauges": dict(self._gauges),
                "means": {k: round(sum(v) / len(v), 6) for k, v in self._samples.items() if v},
                "heartbeats": {
                    name: {
                        "silence_seconds": round(hb.silence_seconds(), 1),
                        "healthy": hb.is_healthy(),
                        "beats": hb.beat_count,
                    }
                    for name, hb in self._heartbeats.items()
                },
            }


# Uygulama genelinde tek kayit.
REGISTRY = MetricsRegistry()


@dataclass
class IexSipDivergence:
    """IEX/SIP sapma raporu (Bolum 7.3 kural 4, Bolum 19.2).

    "Backtest tam SIP, canli IEX. Sapma shadow mode'da OLCULUR ve
    RAPORLANIR."

    Bu sapmayi olcmek, ucretsiz veriyle calismanin bedelini gormenin tek
    yolu. Sapma buyurse ya minimum zaman dilimi yukseltilir ya da Faz
    7'de ucretli SIP acilir.
    """

    samples: list[tuple[float, float]] = field(default_factory=list)

    def record(self, iex_price: float, sip_price: float) -> None:
        if iex_price > 0 and sip_price > 0:
            self.samples.append((iex_price, sip_price))

    @property
    def n(self) -> int:
        return len(self.samples)

    @property
    def mean_absolute_deviation_pct(self) -> float:
        if not self.samples:
            return 0.0
        return sum(abs(i - s) / s for i, s in self.samples) / len(self.samples)

    @property
    def max_deviation_pct(self) -> float:
        if not self.samples:
            return 0.0
        return max(abs(i - s) / s for i, s in self.samples)

    def is_acceptable(self, threshold: float = 0.002) -> bool:
        """Faz 3 kapisi: 'IEX/SIP sapma raporu kabul edilebilir seviyede'."""
        return self.n >= 30 and self.mean_absolute_deviation_pct <= threshold

    def render(self) -> str:
        if self.n == 0:
            return "IEX/SIP sapma: olcum yok"
        verdict = "kabul edilebilir" if self.is_acceptable() else "YUKSEK — minimum zaman dilimi gozden gecirilmeli"
        return (
            f"IEX/SIP sapma (n={self.n}): ortalama %{self.mean_absolute_deviation_pct * 100:.3f}, "
            f"maks %{self.max_deviation_pct * 100:.3f} — {verdict}"
        )
