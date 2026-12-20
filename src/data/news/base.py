"""Haber toplayicilarinin ortak sozlesmesi (Bolum 7.4)."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from threading import Lock

from src.utils.timeutils import now_utc


@dataclass
class RawNews:
    """Normalize edilmis ham haber. Skorlama ayri bir adimdir."""

    external_id: str
    source: str
    published_at: datetime
    headline: str
    tickers: list[str] = field(default_factory=list)
    body: str | None = None
    url: str | None = None
    form_type: str | None = None

    @property
    def age_seconds(self) -> float:
        return (now_utc() - self.published_at).total_seconds()


class RateLimiter:
    """Basit token-bucket. EDGAR ~10 req/s siniri icin (Bolum 7.4).

    Thread-safe: tarayici ve haber toplayici ayni surecte paralel kosar.
    """

    def __init__(self, rate_per_second: float) -> None:
        if rate_per_second <= 0:
            raise ValueError("rate_per_second > 0 olmali")
        self._min_interval = 1.0 / rate_per_second
        self._last = 0.0
        self._lock = Lock()

    def acquire(self) -> None:
        with self._lock:
            now = time.monotonic()
            wait = self._min_interval - (now - self._last)
            if wait > 0:
                time.sleep(wait)
                now = time.monotonic()
            self._last = now


class NewsCollector(ABC):
    """Haber kaynagi arayuzu."""

    source_name: str

    @abstractmethod
    def fetch(self, since: datetime | None = None) -> list[RawNews]:
        """Kaynaktan haberleri cek. Hata durumunda bos liste, exception degil.

        Gerekce: tek bir RSS'in dusmesi tum haber katmanini durdurmamali.
        """
