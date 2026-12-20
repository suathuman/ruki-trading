"""Goreli guc ve korelasyon (Bolum 8.4, 11.3).

Bolum 8.4'un tek cumlelik ozeti: "5 farkli teknoloji hissesi almak TEK
islemdir." Bu modul o tekligi olculebilir hale getirir; risk motoru
(Bolum 11.3) bu olcumu portfoy seviyesinde efektif kaldiraca cevirir.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


def relative_strength(symbol_closes: pd.Series, benchmark_closes: pd.Series, period: int = 20) -> pd.Series:
    """Sembolun endekse gore goreli getirisi.

    Mutlak getiri yaniltir: boga piyasasinda her sey yukselir (Bolum 17.4).
    Goreli guc, "piyasadan daha iyi mi" sorusunu sorar.
    """
    aligned = pd.concat([symbol_closes, benchmark_closes], axis=1, join="inner")
    aligned.columns = ["sym", "bench"]
    sym_ret = aligned["sym"].pct_change(period)
    bench_ret = aligned["bench"].pct_change(period)
    return sym_ret - bench_ret


def rolling_beta(symbol_closes: pd.Series, benchmark_closes: pd.Series, window: int = 60) -> pd.Series:
    """Piyasa betasi. Bolum 17.4 alfa ayristirmasinin girdisi."""
    aligned = pd.concat([symbol_closes, benchmark_closes], axis=1, join="inner")
    aligned.columns = ["sym", "bench"]
    r = aligned.pct_change().dropna()
    cov = r["sym"].rolling(window, min_periods=window // 2).cov(r["bench"])
    var = r["bench"].rolling(window, min_periods=window // 2).var(ddof=0)
    return cov / var.replace(0.0, np.nan)


@dataclass(frozen=True)
class CorrelationSnapshot:
    """Belirli bir andaki korelasyon matrisi ve turevleri."""

    tickers: list[str]
    matrix: pd.DataFrame
    window: int

    def pairwise(self, a: str, b: str) -> float | None:
        if a not in self.matrix.index or b not in self.matrix.columns:
            return None
        value = self.matrix.loc[a, b]
        return None if pd.isna(value) else float(value)

    def average_pairwise(self, subset: list[str] | None = None) -> float:
        """Bir pozisyon kumesinin ortalama ikili korelasyonu.

        Tek veya sifir pozisyonda korelasyon tanimsizdir; 0 doner ki
        korelasyon cezasi (Bolum 11.3) notr kalsin.
        """
        names = [t for t in (subset or self.tickers) if t in self.matrix.index]
        if len(names) < 2:
            return 0.0
        sub = self.matrix.loc[names, names].to_numpy()
        iu = np.triu_indices(len(names), k=1)
        vals = sub[iu]
        vals = vals[~np.isnan(vals)]
        return float(vals.mean()) if len(vals) else 0.0

    def max_correlation_with(self, candidate: str, existing: list[str]) -> float:
        """Aday sembolun mevcut pozisyonlarla EN YUKSEK korelasyonu.

        Ortalama degil maksimum kullaniyoruz: tek bir neredeyse-ozdes
        pozisyon, ortalamanin icinde kaybolmamali.
        """
        vals = [
            c for t in existing if (c := self.pairwise(candidate, t)) is not None
        ]
        return max(vals) if vals else 0.0


def correlation_matrix(closes: dict[str, pd.Series], window: int = 60, min_periods: int = 30) -> CorrelationSnapshot:
    """Getiri korelasyon matrisi.

    Fiyat degil GETIRI korelasyonu kullanilir; fiyat seviyeleri ortak
    trend yuzunden hemen her seyi korele gosterir (sahte korelasyon).
    """
    if not closes:
        return CorrelationSnapshot([], pd.DataFrame(), window)
    frame = pd.DataFrame({t: s for t, s in closes.items()}).sort_index()
    returns = frame.pct_change().tail(window)
    matrix = returns.corr(min_periods=min_periods)
    return CorrelationSnapshot(list(frame.columns), matrix, window)


def effective_leverage(
    notionals: dict[str, float], equity: float, avg_pairwise_corr: float
) -> float:
    """Portfoy efektif kaldiraci (Bolum 11.3 formulu).

        effective = (Sum notional / equity) x correlation_penalty
        penalty   = 1 + (avg_corr x (n - 1) x 0.5)

    Gerekce (Bolum 11.3): 3 pozisyonun her biri 2x kaldiracli ve
    korelasyonu 0.9 ise portfoy efektif kaldiraci 2x degil ~5x'tir.
    """
    if equity <= 0:
        return float("inf")
    n = len(notionals)
    if n == 0:
        return 0.0
    gross = sum(abs(v) for v in notionals.values()) / equity
    penalty = 1.0 + (max(0.0, avg_pairwise_corr) * (n - 1) * 0.5)
    return gross * penalty


def sector_exposure(notionals: dict[str, float], sectors: dict[str, str]) -> dict[str, float]:
    """Sektor bazinda nominal maruziyet."""
    out: dict[str, float] = {}
    for ticker, notional in notionals.items():
        sector = sectors.get(ticker, "unknown")
        out[sector] = out.get(sector, 0.0) + abs(notional)
    return out
