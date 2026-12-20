"""Hesap <-> enstruman para birimi koprusu.

NEDEN VAR:
  Demo hesabi CHF, islem gordugumuz hisseler USD fiyatli. Risk
  limitleri hesap biriminde ("ozkaynagin %1'i"), stop mesafeleri
  enstruman biriminde. Ikisini cevirmeden kullanmak, kur farki kadar
  (CHF/USD'de ~%25) sistematik hata demektir — ve hata SESSIZDIR,
  cunku sonuc makul gorunur.

TASARIM: BILINMIYORSA ISLEM YOK.
  Kur alinamadiginda 1.0 varsayip devam etmek, %25 yanlis boyutla
  islem yapmaktir. Bu modul o durumda None doner ve cagiran taraf
  islemi ATLAR. "Bilmiyorum" durumunda risk almamak, bu projedeki
  diger karar noktalariyla ayni ilke.

ONBELLEK:
  Kur gun icinde binde birler mertebesinde oynar; her sinyalde ag
  cagrisi yapmak hem yavas hem gereksiz. Gunluk onbellek yeterli ve
  ECB zaten gunde bir kez yayinlar.
"""

from __future__ import annotations

import logging
from datetime import date

log = logging.getLogger(__name__)


class FxBridge:
    """Hesap para biriminden enstruman para birimine kur saglar."""

    def __init__(self, account_currency: str, provider=None) -> None:  # noqa: ANN001
        self.account_currency = (account_currency or "USD").upper()
        self._provider = provider
        self._cache: dict[tuple[str, date], float] = {}
        self._warned: set[str] = set()

    def _fx(self):  # noqa: ANN202
        if self._provider is None:
            from src.data.fx import FxRates

            self._provider = FxRates()
        return self._provider

    def rate(self, instrument_currency: str, when: date | None = None) -> float | None:
        """1 hesap birimi = kac enstruman birimi?

        Returns:
            Kur, ya da alinamadiysa None. None donmesi "islem yapma"
            demektir; 1.0 varsayilmaz.
        """
        target = (instrument_currency or "USD").upper()
        if target == self.account_currency:
            return 1.0

        day = when or date.today()
        key = (target, day)
        if key in self._cache:
            return self._cache[key]

        try:
            quote = self._fx().get(day, self.account_currency, target)
        except Exception as exc:  # noqa: BLE001
            log.warning("kur alinamadi (%s->%s): %s", self.account_currency, target, exc)
            return None

        if quote is None or quote.rate <= 0:
            if target not in self._warned:
                log.warning(
                    "%s->%s kuru alinamadi — bu para birimindeki enstrumanlarda "
                    "ISLEM YAPILMAYACAK",
                    self.account_currency, target,
                )
                self._warned.add(target)
            return None

        self._cache[key] = quote.rate
        return quote.rate

    def describe(self, instrument_currency: str) -> str:
        rate = self.rate(instrument_currency)
        if rate is None:
            return f"{self.account_currency}->{instrument_currency}: BILINMIYOR"
        return f"1 {self.account_currency} = {rate:.4f} {instrument_currency.upper()}"
