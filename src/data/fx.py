"""Doviz kuru — vergi beyani icin (Bolum 21.3).

  "Sistem tum islemleri vergi beyanina uygun formatta loglar (tarih,
   sembol, adet, fiyat, spread, PARA BIRIMI, CHF KURU) ve yillik rapor
   uretir."

NEDEN KUR ISLEM ANINDA KAYDEDILIR:
  Kuru sonradan hesaplamak yanlistir. Vergi acisindan gecerli olan
  ISLEM ANINDAKI kurdur; o an gecince bir daha tam olarak bilinemez
  (tarihsel kur verisi gunluk cozunurluktedir, islem ani degil).

  Ayrica bir vergi denetiminde "kuru sonradan tahmin ettim" kabul
  edilebilir bir cevap degildir.

KAYNAK (ucretsiz):
  Frankfurter API — Avrupa Merkez Bankasi'nin yayinladigi resmi
  referans kurlari sunar. Anahtar gerektirmez. ECB kurlari resmi
  oldugu icin vergi beyaninda savunulabilir.

  Yedek: exchangerate.host (yine anahtarsiz).

ONEMLI SINIR:
  ECB kurlari HAFTA ICI, gunde bir kez (CET 16:00) yayinlanir. Yani
  gun ici bir islemin kuru en fazla gunluk cozunurluktedir. Bu, vergi
  beyani icin yeterlidir ama sistem bunu bir GERCEK gibi degil bir
  YAKLASIKLIK gibi ele almali — `is_exact` bayragi bunu tasir.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache

from src.data.news.base import RateLimiter

log = logging.getLogger(__name__)

FRANKFURTER_URL = "https://api.frankfurter.app"
FALLBACK_URL = "https://api.exchangerate.host"
FX_RATE_PER_SECOND = 2.0

# Kur bulunamazsa ne kadar geriye bakilir (hafta sonu + tatil).
MAX_LOOKBACK_DAYS = 7


@dataclass(frozen=True)
class FxRate:
    """Bir gunun kuru."""

    base: str
    quote: str
    rate: float
    as_of: date
    requested_for: date
    source: str

    @property
    def is_exact(self) -> bool:
        """Istenen GUNUN kuru mu, yoksa geriye dogru en yakin mi?

        Hafta sonu ve tatillerde ECB kur yayinlamaz; o gunler icin en
        yakin onceki is gunu kullanilir. Vergi beyaninda bu kabul edilir
        ama kayitta ISARETLENMELIDIR.
        """
        return self.as_of == self.requested_for

    def convert(self, amount: float) -> float:
        return amount * self.rate

    def __str__(self) -> str:
        suffix = "" if self.is_exact else f" (en yakin: {self.as_of})"
        return f"1 {self.base} = {self.rate:.5f} {self.quote} @ {self.requested_for}{suffix}"


class FxRates:
    """Tarihsel doviz kuru saglayicisi."""

    def __init__(self, session=None) -> None:  # noqa: ANN001
        self._session = session
        self._limiter = RateLimiter(FX_RATE_PER_SECOND)
        self._cache: dict[tuple[str, str, date], FxRate] = {}

    def _http(self):  # noqa: ANN202
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    def get(self, when: date, base: str = "USD", quote: str = "CHF") -> FxRate | None:
        """Belirli bir gunun kuru.

        Kur bulunamazsa geriye dogru en fazla `MAX_LOOKBACK_DAYS` bakilir
        (hafta sonu/tatil). Hicbir sey bulunamazsa None doner — UYDURMA
        BIR KUR DONDURULMEZ, cunku yanlis kur yanlis vergi beyanidir.
        """
        key = (base, quote, when)
        if key in self._cache:
            return self._cache[key]

        rate = self._fetch(when, base, quote)
        if rate is not None:
            self._cache[key] = rate
        return rate

    def _fetch(self, when: date, base: str, quote: str) -> FxRate | None:
        if base == quote:
            return FxRate(base, quote, 1.0, when, when, "identity")

        # Frankfurter zaten en yakin onceki is gununu dondurur.
        self._limiter.acquire()
        try:
            resp = self._http().get(
                f"{FRANKFURTER_URL}/{when.isoformat()}",
                params={"from": base, "to": quote},
                timeout=20,
            )
            if resp.status_code == 200:
                payload = resp.json()
                value = (payload.get("rates") or {}).get(quote)
                if value:
                    return FxRate(
                        base=base, quote=quote, rate=float(value),
                        as_of=date.fromisoformat(payload.get("date", when.isoformat())),
                        requested_for=when, source="frankfurter/ECB",
                    )
        except Exception as exc:  # noqa: BLE001
            log.warning("frankfurter kur alinamadi (%s): %s", when, exc)

        return self._fetch_fallback(when, base, quote)

    def _fetch_fallback(self, when: date, base: str, quote: str) -> FxRate | None:
        self._limiter.acquire()
        try:
            resp = self._http().get(
                f"{FALLBACK_URL}/{when.isoformat()}",
                params={"base": base, "symbols": quote},
                timeout=20,
            )
            if resp.status_code != 200:
                return None
            payload = resp.json()
            value = (payload.get("rates") or {}).get(quote)
            if not value:
                return None
            return FxRate(
                base=base, quote=quote, rate=float(value),
                as_of=date.fromisoformat(payload.get("date", when.isoformat())),
                requested_for=when, source="exchangerate.host",
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("yedek kur da alinamadi (%s): %s", when, exc)
            return None

    def get_series(
        self, start: date, end: date, base: str = "USD", quote: str = "CHF"
    ) -> dict[date, float]:
        """Bir donemin tum kurlari — yillik rapor icin tek cagri."""
        if base == quote:
            days = (end - start).days
            return {start + timedelta(days=i): 1.0 for i in range(days + 1)}

        self._limiter.acquire()
        try:
            resp = self._http().get(
                f"{FRANKFURTER_URL}/{start.isoformat()}..{end.isoformat()}",
                params={"from": base, "to": quote},
                timeout=30,
            )
            if resp.status_code != 200:
                return {}
            rates = (resp.json() or {}).get("rates", {})
            return {
                date.fromisoformat(day): float(values[quote])
                for day, values in rates.items()
                if quote in values
            }
        except Exception as exc:  # noqa: BLE001
            log.warning("kur serisi alinamadi: %s", exc)
            return {}


@lru_cache(maxsize=1)
def default_provider() -> FxRates:
    return FxRates()


def rate_for(when: date, base: str = "USD", quote: str = "CHF") -> float | None:
    """Kisayol: bir gunun kur degeri."""
    rate = default_provider().get(when, base, quote)
    return rate.rate if rate else None
