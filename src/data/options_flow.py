"""Opsiyon zinciri anlik goruntusu — ILERIYE DONUK biriktirme.

DURUST BASLANGIC: BU SINYAL BUGUN BACKTEST EDILEMEZ.

  Sembol bazinda TARIHSEL opsiyon verisi ucretsiz olarak MEVCUT DEGIL.
  Denenen ve reddedilen kaynaklar:

    CBOE CDN (market statistics, gunluk)  -> HTTP 403
    OCC volume-and-open-interest API      -> HTTP 403
    OCC series-search                     -> 200 ama yalnizca guncel seri
    yfinance option_chain                 -> yalnizca ANLIK zincir

  yfinance zincir veriyor ama GECMIS vermiyor. Yani "opsiyon akisi
  sinyali calisiyor mu" sorusu bugun olculemez.

  Bu, sinyalin kotu oldugu anlamina GELMEZ; olculemedigi anlamina gelir.
  Ikisini karistirmak, olculmemis bir seyi "denedik olmadi" diye
  kaydetmek olur.

O HALDE NE YAPILIR:
  Ayni sey shadow mode'da yapildigi gibi: bugunden itibaren gunluk
  anlik goruntu biriktirilir. Uc-alti ay sonra olculebilir bir seri
  olusur. Veri toplamaya BUGUN baslamak, alti ay sonra "keske
  baslasaydik" dememenin tek yoludur.

NE OLCULUR (her sembol, her gun):
  put/call HACIM orani     — gunluk akis, yonlu bahis gostergesi
  put/call ACIK POZISYON   — birikmis konumlanma
  ima edilen volatilite egimi — OTM put IV eksi OTM call IV; "korunma
      ne kadar pahali" sorusunun cevabi ve carpiklik beklentisini tasir
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime

import numpy as np

log = logging.getLogger(__name__)

# Bu araligin disindaki kullanim fiyatlari egim hesabina girmez.
# Cok uzak opsiyonlar likit degildir ve IV degerleri gurultudur.
MONEYNESS_LOW = 0.85
MONEYNESS_HIGH = 1.15

MIN_OPEN_INTEREST = 10
MIN_CONTRACTS_FOR_SKEW = 3


@dataclass(frozen=True)
class OptionsSnapshot:
    """Bir sembolun bir gunluk opsiyon konumlanmasi."""

    ticker: str
    day: date
    spot: float
    call_volume: float
    put_volume: float
    call_open_interest: float
    put_open_interest: float
    otm_put_iv: float
    otm_call_iv: float
    n_contracts: int

    @property
    def put_call_volume_ratio(self) -> float | None:
        total = self.call_volume + self.put_volume
        if total <= 0:
            return None
        return self.put_volume / total

    @property
    def put_call_oi_ratio(self) -> float | None:
        total = self.call_open_interest + self.put_open_interest
        if total <= 0:
            return None
        return self.put_open_interest / total

    @property
    def iv_skew(self) -> float | None:
        """OTM put IV eksi OTM call IV.

        Pozitif = asagi korunma pahali (korku). Bu, ham put/call
        oranindan daha bilgilendiricidir cunku FIYATI olcer, adedi degil:
        cok sayida ucuz put alinmasiyla az sayida pahali put alinmasi
        ayni orani verir ama farkli sey soyler.
        """
        if self.otm_put_iv <= 0 or self.otm_call_iv <= 0:
            return None
        return self.otm_put_iv - self.otm_call_iv

    def as_dict(self) -> dict:
        return {
            "ticker": self.ticker, "day": self.day.isoformat(),
            "spot": round(self.spot, 4),
            "call_volume": self.call_volume, "put_volume": self.put_volume,
            "call_oi": self.call_open_interest, "put_oi": self.put_open_interest,
            "otm_put_iv": round(self.otm_put_iv, 6),
            "otm_call_iv": round(self.otm_call_iv, 6),
            "n_contracts": self.n_contracts,
        }


def summarise_chain(
    ticker: str, day: date, spot: float, calls, puts,  # noqa: ANN001
) -> OptionsSnapshot | None:
    """Bir opsiyon zincirini tek satirlik ozete indirger.

    Args:
        calls, puts: strike / volume / openInterest / impliedVolatility
            sutunlari olan tablolar (yfinance bicimi).
    """
    if spot <= 0:
        return None

    def column(frame, name: str) -> np.ndarray:  # noqa: ANN001
        if frame is None or len(frame) == 0 or name not in frame:
            return np.array([])
        return np.nan_to_num(frame[name].to_numpy(dtype=float), nan=0.0)

    call_strikes, put_strikes = column(calls, "strike"), column(puts, "strike")
    call_volume = float(column(calls, "volume").sum())
    put_volume = float(column(puts, "volume").sum())
    call_oi = float(column(calls, "openInterest").sum())
    put_oi = float(column(puts, "openInterest").sum())

    def average_iv(strikes: np.ndarray, frame, otm_above: bool) -> float:  # noqa: ANN001
        """Paranin disindaki (OTM) opsiyonlarin ortalama IV'si.

        Likidite suzgeci: acik pozisyonu dusuk sozlesmelerin IV'si
        gurultudur ve ortalamayi ele gecirir.
        """
        if strikes.size == 0:
            return 0.0
        ivs = column(frame, "impliedVolatility")
        ois = column(frame, "openInterest")
        if ivs.size != strikes.size:
            return 0.0
        moneyness = strikes / spot
        selected = (
            (moneyness > 1.0) if otm_above else (moneyness < 1.0)
        ) & (moneyness >= MONEYNESS_LOW) & (moneyness <= MONEYNESS_HIGH)
        selected &= (ois >= MIN_OPEN_INTEREST) & (ivs > 0)
        if selected.sum() < MIN_CONTRACTS_FOR_SKEW:
            return 0.0
        return float(ivs[selected].mean())

    return OptionsSnapshot(
        ticker=ticker, day=day, spot=spot,
        call_volume=call_volume, put_volume=put_volume,
        call_open_interest=call_oi, put_open_interest=put_oi,
        otm_put_iv=average_iv(put_strikes, puts, otm_above=False),
        otm_call_iv=average_iv(call_strikes, calls, otm_above=True),
        n_contracts=int(len(call_strikes) + len(put_strikes)),
    )


class OptionsBook:
    """Biriken anlik goruntuler ve sembol-ici sapma hesabi."""

    def __init__(self) -> None:
        self.series: dict[str, list[OptionsSnapshot]] = {}

    def add(self, snapshot: OptionsSnapshot) -> None:
        self.series.setdefault(snapshot.ticker, []).append(snapshot)

    def sort(self) -> None:
        for records in self.series.values():
            records.sort(key=lambda s: s.day)

    def z_score(
        self, ticker: str, when: date, field: str = "put_call_volume_ratio",
        lookback: int = 60, recent: int = 5, min_history: int = 30,
    ) -> float | None:
        """Sembolun KENDI gecmisine gore sapma.

        Ham oran kullanilamaz: bazi sembollerde put/call orani yapisal
        olarak yuksektir (temettu hissesi uzerine surekli covered call,
        endeks bilesenlerinde korunma). Ham oranla siralamak sinyal
        degil sembol secimi olur — ayni gerekce kisa hacim modulunde
        de gecerli.
        """
        records = self.series.get(ticker)
        if not records:
            return None
        history = [s for s in records if s.day <= when]
        if len(history) < min_history:
            return None

        def value(snapshot: OptionsSnapshot) -> float | None:
            return getattr(snapshot, field)

        window = [v for v in (value(s) for s in history[-lookback:]) if v is not None]
        tail = [v for v in (value(s) for s in history[-recent:]) if v is not None]
        if len(window) < min_history or not tail:
            return None

        values = np.array(window)
        std = float(values.std(ddof=1))
        mean = float(values.mean())
        # Kayan nokta gurultusune bolmeye karsi (kisa hacim modulunde
        # bu tam olarak sahte sinyal uretmisti).
        if std < max(1e-6, abs(mean) * 1e-6):
            return None
        return (float(np.mean(tail)) - mean) / std

    def coverage(self) -> dict:
        total = sum(len(v) for v in self.series.values())
        days = {s.day for records in self.series.values() for s in records}
        return {
            "tickers": len(self.series),
            "snapshots": total,
            "days": len(days),
            "first": min(days).isoformat() if days else None,
            "last": max(days).isoformat() if days else None,
        }

    def is_measurable(self, min_days: int = 60) -> bool:
        """Olcum icin yeterli gecmis birikti mi?

        Bu esigin altinda sinyal olculmez — yetersiz veriyle olcup
        "calismiyor" demek, olcmemekten daha kotudur.
        """
        return self.coverage()["days"] >= min_days
