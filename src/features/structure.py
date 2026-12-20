"""Piyasa yapisi (Bolum 8.2): swing noktalari, destek/direnc, gap sinifi."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

import numpy as np
import pandas as pd


class SwingType(str, Enum):
    HIGH = "high"
    LOW = "low"


class GapType(str, Enum):
    """Bolum 8.2 gap siniflandirmasi."""

    NONE = "none"
    BREAKAWAY = "breakaway"    # sikismadan cikis — devam beklenir
    RUNAWAY = "runaway"        # trend ortasi — devam beklenir
    EXHAUSTION = "exhaustion"  # trend sonu — donus riski
    COMMON = "common"          # anlamsiz


@dataclass(frozen=True)
class SwingPoint:
    index: int
    price: float
    kind: SwingType


def find_swings(df: pd.DataFrame, left: int = 3, right: int = 3) -> list[SwingPoint]:
    """Fraktal swing noktalari.

    Bir tepe, solunda `left` ve saginda `right` mumdan yuksekse tepedir.
    DIKKAT: sagdaki mumlar gerektigi icin bir swing ancak `right` mum
    SONRA teyit edilir. Bu gecikme gercektir ve gizlenmemelidir; strateji
    tarafinda `confirmed_swings` kullanilir.
    """
    highs, lows = df["high"].to_numpy(), df["low"].to_numpy()
    out: list[SwingPoint] = []
    for i in range(left, len(df) - right):
        window_h = highs[i - left : i + right + 1]
        window_l = lows[i - left : i + right + 1]
        if highs[i] == window_h.max() and (window_h.argmax() == left):
            out.append(SwingPoint(i, float(highs[i]), SwingType.HIGH))
        elif lows[i] == window_l.min() and (window_l.argmin() == left):
            out.append(SwingPoint(i, float(lows[i]), SwingType.LOW))
    return out


def confirmed_swings(df: pd.DataFrame, as_of: int, left: int = 3, right: int = 3) -> list[SwingPoint]:
    """`as_of` indeksinde BILINEBILIR swing noktalari.

    Bir swing yalnizca teyit mumlari tamamlandiysa bilinir; bu yuzden
    index + right <= as_of sarti. Bu satir olmadan yapi analizi
    look-ahead yapar.
    """
    return [s for s in find_swings(df, left, right) if s.index + right <= as_of]


def structure_state(swings: list[SwingPoint]) -> str:
    """HH/HL (yukselen), LH/LL (alcalan) veya belirsiz."""
    highs = [s for s in swings if s.kind is SwingType.HIGH][-2:]
    lows = [s for s in swings if s.kind is SwingType.LOW][-2:]
    if len(highs) < 2 or len(lows) < 2:
        return "undefined"
    hh = highs[-1].price > highs[-2].price
    hl = lows[-1].price > lows[-2].price
    lh = highs[-1].price < highs[-2].price
    ll = lows[-1].price < lows[-2].price
    if hh and hl:
        return "uptrend"       # higher high + higher low
    if lh and ll:
        return "downtrend"
    return "sideways"


def support_resistance(
    df: pd.DataFrame, as_of: int, lookback: int = 120, tolerance_pct: float = 0.01, min_touches: int = 2
) -> dict[str, list[float]]:
    """Fraktal + dokunus yogunlugu ile destek/direnc seviyeleri.

    Seviyeler, birbirine `tolerance_pct` kadar yakin swing noktalarinin
    kumelenmesiyle bulunur; tek dokunuslu seviye seviye sayilmaz.
    """
    window_start = max(0, as_of - lookback)
    sub = df.iloc[window_start : as_of + 1]
    if len(sub) < 10:
        return {"support": [], "resistance": []}

    swings = confirmed_swings(sub.reset_index(drop=True), len(sub) - 1)
    out: dict[str, list[float]] = {"support": [], "resistance": []}
    for kind, key in ((SwingType.LOW, "support"), (SwingType.HIGH, "resistance")):
        prices = sorted(s.price for s in swings if s.kind is kind)
        clusters: list[list[float]] = []
        for p in prices:
            if clusters and abs(p - clusters[-1][-1]) / max(clusters[-1][-1], 1e-9) <= tolerance_pct:
                clusters[-1].append(p)
            else:
                clusters.append([p])
        out[key] = [round(float(np.mean(c)), 4) for c in clusters if len(c) >= min_touches]
    return out


def classify_gap(
    df: pd.DataFrame, index: int, atr_series: pd.Series, trend_state: str, min_gap_atr: float = 0.5
) -> GapType:
    """Acilis boslugunu siniflandirir (Bolum 8.2).

    Ayrim onemli: breakaway/runaway gapler devam, exhaustion gapleri
    donus anlatir. Ayni yonlu ayni buyuklukteki iki gap zit islem gerektirir.
    """
    if index < 1 or index >= len(df):
        return GapType.NONE
    prev_close = float(df["close"].iloc[index - 1])
    today_open = float(df["open"].iloc[index])
    a = float(atr_series.iloc[index - 1]) if not pd.isna(atr_series.iloc[index - 1]) else 0.0
    if a <= 0:
        return GapType.NONE

    gap = today_open - prev_close
    if abs(gap) < min_gap_atr * a:
        return GapType.NONE
    if abs(gap) < 1.0 * a:
        return GapType.COMMON

    # Trend yonunde ve trend zaten uzun sure kostuysa tukenme suphesi.
    ret_20 = df["close"].pct_change(20).iloc[index - 1] if index > 20 else 0.0
    extended = abs(ret_20) > 0.20 if pd.notna(ret_20) else False

    if trend_state == "sideways" or trend_state == "undefined":
        return GapType.BREAKAWAY
    aligned = (gap > 0 and trend_state == "uptrend") or (gap < 0 and trend_state == "downtrend")
    if aligned:
        return GapType.EXHAUSTION if extended else GapType.RUNAWAY
    return GapType.BREAKAWAY
