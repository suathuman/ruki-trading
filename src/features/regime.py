"""Rejim tespiti (Bolum 8.3) — "cogu botun oldugu yer".

Bolum 17.8'in tasidigi gercek: bir strateji "iyi" veya "kotu" degildir,
BELIRLI BIR REJIMDE iyidir. Rejim yanlis tespit edilirse dogru strateji
yanlis piyasada kosar ve para kaybeder (Reflect'te B kategorisi).

Oncelik sirasi kasitli: KRIZ her seyi ezer, sonra yuksek volatilite,
sonra trend, geriye kalan yatay.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

import pandas as pd

from src.config.schema import Regime


@dataclass(frozen=True)
class RegimeState:
    regime: Regime
    adx: float | None
    atr_percentile: float | None
    vix: float | None
    index_daily_return: float | None
    reasons: list[str]

    @property
    def blocks_new_positions(self) -> bool:
        """Bolum 8.3: kriz rejiminde YENI POZISYON YOK."""
        return self.regime is Regime.CRISIS

    @property
    def size_multiplier(self) -> float:
        """Rejimin pozisyon boyutuna etkisi (Bolum 8.3 tablosu)."""
        return {
            Regime.TREND: 1.0,
            Regime.RANGE: 1.0,
            Regime.HIGH_VOL: 0.5,   # pozisyon boyutu yariya
            Regime.CRISIS: 0.0,
        }[self.regime]


# Bolum 8.3 tablosundaki esikler.
ADX_TREND_MIN = 25.0
ADX_RANGE_MAX = 20.0
ATR_PERCENTILE_HIGH = 0.80
VIX_CRISIS = 30.0
INDEX_CRISIS_RETURN = -0.03


def detect_regime(
    adx: float | None,
    atr_percentile: float | None,
    ema_stack_aligned: bool | None = None,
    vix: float | None = None,
    index_daily_return: float | None = None,
    bb_width: float | None = None,
) -> RegimeState:
    """Tek bir an icin rejim.

    Args:
        adx: ADX(14). None ise trend tespiti yapilamaz.
        atr_percentile: ATR'nin 252 gunluk yuzdeligi (0..1).
        ema_stack_aligned: EMA 9>21>50 (veya tersi) sirali mi.
        vix: VIX kapanisi. None ise kriz tespiti yalnizca endeks getirisine dayanir.
        index_daily_return: SPX/SPY gunluk getirisi (-0.03 = -%3).
        bb_width: Bollinger bant genisligi (yatay teyidi).
    """
    reasons: list[str] = []

    # 1) KRIZ — her seyi ezer.
    if vix is not None and vix > VIX_CRISIS:
        reasons.append(f"VIX {vix:.1f} > {VIX_CRISIS}")
        return RegimeState(Regime.CRISIS, adx, atr_percentile, vix, index_daily_return, reasons)
    if index_daily_return is not None and index_daily_return <= INDEX_CRISIS_RETURN:
        reasons.append(f"endeks gunluk {index_daily_return:.2%} <= {INDEX_CRISIS_RETURN:.0%}")
        return RegimeState(Regime.CRISIS, adx, atr_percentile, vix, index_daily_return, reasons)

    # 2) YUKSEK VOLATILITE — trendden once bakilir; volatil bir trend hala
    #    yarim boyutla islenmeli.
    if atr_percentile is not None and atr_percentile > ATR_PERCENTILE_HIGH:
        reasons.append(f"ATR yuzdeligi {atr_percentile:.2f} > {ATR_PERCENTILE_HIGH}")
        return RegimeState(Regime.HIGH_VOL, adx, atr_percentile, vix, index_daily_return, reasons)

    # 3) TREND
    if adx is not None and adx > ADX_TREND_MIN:
        if ema_stack_aligned is None or ema_stack_aligned:
            reasons.append(f"ADX {adx:.1f} > {ADX_TREND_MIN}" + ("" if ema_stack_aligned is None else ", EMA sirali"))
            return RegimeState(Regime.TREND, adx, atr_percentile, vix, index_daily_return, reasons)
        reasons.append(f"ADX {adx:.1f} yuksek ama EMA sirali degil")

    # 4) YATAY
    if adx is not None and adx < ADX_RANGE_MAX:
        reasons.append(f"ADX {adx:.1f} < {ADX_RANGE_MAX}")
        if bb_width is not None:
            reasons.append(f"BB genisligi {bb_width:.3f}")
        return RegimeState(Regime.RANGE, adx, atr_percentile, vix, index_daily_return, reasons)

    # Ara bolge (20 <= ADX <= 25): net degil. Yatay kabul ediyoruz cunku
    # yatay stratejileri sikı stoplu ve daha az agresif.
    reasons.append("ADX ara bolgede (20-25), net trend yok")
    return RegimeState(Regime.RANGE, adx, atr_percentile, vix, index_daily_return, reasons)


def ema_aligned(ema9: float | None, ema21: float | None, ema50: float | None) -> bool | None:
    """EMA'lar tek yonde sirali mi (Bolum 8.3 'EMA sirali')."""
    if None in (ema9, ema21, ema50) or any(pd.isna(x) for x in (ema9, ema21, ema50)):
        return None
    a, b, c = cast(float, ema9), cast(float, ema21), cast(float, ema50)  # None excluded above
    return (a > b > c) or (a < b < c)


def regime_series(
    decision: pd.DataFrame, vix: pd.Series | None = None, index_returns: pd.Series | None = None
) -> pd.Series:
    """Karar cercevesinden rejim serisi uretir (backtest icin)."""
    out = []
    for i in range(len(decision)):
        row = decision.iloc[i]
        out.append(
            detect_regime(
                adx=_f(row.get("adx")),
                atr_percentile=_f(row.get("atr_percentile")),
                ema_stack_aligned=ema_aligned(_f(row.get("ema_9")), _f(row.get("ema_21")), _f(row.get("ema_50"))),
                vix=_f(vix.iloc[i]) if vix is not None and i < len(vix) else None,
                index_daily_return=_f(index_returns.iloc[i]) if index_returns is not None and i < len(index_returns) else None,
                bb_width=_f(row.get("bb_width")),
            ).regime.value
        )
    return pd.Series(out, index=decision.index, name="regime")


def _f(value) -> float | None:  # noqa: ANN001
    if value is None or pd.isna(value):
        return None
    return float(value)
