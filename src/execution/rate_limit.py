"""Capital.com hiz sinirlari (Bolum 14.1).

| Kisit                    | Deger          |
|--------------------------|----------------|
| REST istek hizi          | 10/saniye      |
| Pozisyon acma            | 1 / 0.1 saniye |
| POST /session            | 1/saniye       |
| Demo pozisyon POST       | 1000/saat      |

Bunlar oneri degil; asilirsa broker istekleri reddeder ve sistem
"emir gitti mi gitmedi mi" belirsizligine duser — mutabakatin en
sevmedigi durum.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass


class TokenBucket:
    """Sabit araliklı hiz sinirlayici. Thread-safe."""

    def __init__(self, rate_per_second: float, name: str = "") -> None:
        if rate_per_second <= 0:
            raise ValueError("rate_per_second > 0 olmali")
        self.name = name
        self._min_interval = 1.0 / rate_per_second
        # None = henuz hic istek yapilmadi. 0.0 kullanmak, monotonik saatin
        # 0'a yakin basladigi durumlarda ILK istegi de bekletirdi; bootstrap
        # kapisinda (POST /session, 1/sn) bu her baslangicta bosuna 1 saniye
        # demek olurdu.
        self._last: float | None = None
        self._lock = threading.Lock()

    def acquire(self, sleeper=time.sleep, clock=time.monotonic) -> float:
        """Sirasini bekler. Bekledigi sureyi dondurur (test icin)."""
        with self._lock:
            now = clock()
            if self._last is None:
                self._last = now
                return 0.0
            wait = self._min_interval - (now - self._last)
            if wait > 0:
                sleeper(wait)
                now = max(clock(), self._last + self._min_interval)
            else:
                wait = 0.0
            self._last = now
            return max(0.0, wait)


class SlidingWindowLimiter:
    """Kayan pencere sayaci. 'Saatte 1000 istek' gibi kisitlar icin."""

    def __init__(self, max_events: int, window_seconds: float, name: str = "") -> None:
        self.name = name
        self.max_events = max_events
        self.window = window_seconds
        self._events: deque[float] = deque()
        self._lock = threading.Lock()

    def try_acquire(self, clock=time.monotonic) -> bool:
        with self._lock:
            now = clock()
            while self._events and now - self._events[0] > self.window:
                self._events.popleft()
            if len(self._events) >= self.max_events:
                return False
            self._events.append(now)
            return True

    def remaining(self, clock=time.monotonic) -> int:
        with self._lock:
            now = clock()
            while self._events and now - self._events[0] > self.window:
                self._events.popleft()
            return self.max_events - len(self._events)


@dataclass
class CapitalRateLimits:
    """Capital.com'un tum hiz sinirlari tek yerde.

    `session_gate` bir BOOTSTRAP KAPISIDIR (Bolum 14.1): POST /session
    saniyede 1 ile sinirli ve birden fazla bilesen (REST + WS) ayni anda
    oturum acmaya calisabilir. Paylasimli kilit olmadan iki bilesen ayni
    saniyede oturum acar ve ikisi de reddedilir.
    """

    general: TokenBucket
    position: TokenBucket
    session_gate: TokenBucket
    demo_position_hourly: SlidingWindowLimiter

    @classmethod
    def default(cls, is_demo: bool = True) -> CapitalRateLimits:
        return cls(
            general=TokenBucket(10.0, "rest_general"),
            position=TokenBucket(10.0, "position_open"),  # 1 / 0.1 sn
            session_gate=TokenBucket(1.0, "post_session"),
            demo_position_hourly=SlidingWindowLimiter(
                1000 if is_demo else 100_000, 3600.0, "demo_position_hourly"
            ),
        )
