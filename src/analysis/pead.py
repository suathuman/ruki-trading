"""PEAD testi — kazanc SURPRIZINE kosullu surukleme.

NEDEN ONCEKI TESTLER YETERSIZDI:
  `event_study.py` "8-K var mi" diye sordu. Ama PEAD literaturu
  suruklemenin olayin VARLIGINA degil, SURPRIZIN BUYUKLUGUNE kosullu
  oldugunu soyluyor. Beklendigi gibi gelen bir kazancta surukleme
  beklenmez.

  Yani onceki test, olgunun kosullandigi degiskeni hic olcmedi. Bu
  modul o eksigi kapatir.

YONTEM (Bernard & Thomas 1989):
  1. SUE = (EPS(q) - EPS(q-4)) / std(gecmis surprizler)
  2. Sirketler SUE'ya gore ONLUKLERE (decile) ayrilir
  3. Her onluk icin aciklama SONRASI kumulatif anormal getiri olculur
  4. PEAD varsa: en ust onluk POZITIF, en alt onluk NEGATIF surukler
     ve aradaki fark (long-short) monoton artar

MONOTONLUK KRITIK:
  Tek bir onlugun pozitif cikmasi sanstir; SUE arttikca suruklemenin
  DUZENLI artmasi bir olgudur. Bu yuzden test yalnizca en ust onluge
  degil, tum onluklerin siralamasina bakar.

Plasebo yine sart: bu evren survivorship tasiyorsa her onluk pozitif
gorunebilir. Onemli olan ONLUKLER ARASI FARK, mutlak seviye degil.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from src.analysis.event_study import _se_is_usable, compute_abnormal_returns
from src.utils.session_lookup import session_index as _session_index


@dataclass(frozen=True)
class PeadObservation:
    """Bir kazanc aciklamasi ve sonrasindaki anormal getiriler."""

    ticker: str
    filed: date
    sue: float
    surprise: float
    car_1: float
    """t+1 kumulatif anormal getiri (aciklama gunu HARIC)."""
    car_5: float
    car_20: float
    car_60: float
    event_day_car: float
    """Aciklama gunu — genelde bosluk, ISLENEMEZ."""

    @property
    def is_positive_surprise(self) -> bool:
        return self.sue > 0


@dataclass
class DecileResult:
    """Bir SUE onlugunun surukleme istatistigi."""

    decile: int
    n: int
    mean_sue: float
    car_5: dict
    car_20: dict
    car_60: dict

    def render(self) -> str:
        return (
            f"  D{self.decile:<2d} SUE {self.mean_sue:>+7.2f}  n={self.n:>5,}  "
            f"CAR5 %{self.car_5['mean'] * 100:>+6.3f} (t={self.car_5['t']:>+5.2f})  "
            f"CAR20 %{self.car_20['mean'] * 100:>+6.3f} (t={self.car_20['t']:>+5.2f})  "
            f"CAR60 %{self.car_60['mean'] * 100:>+6.3f} (t={self.car_60['t']:>+5.2f})"
        )


@dataclass
class PeadResult:
    observations: list[PeadObservation] = field(default_factory=list)
    deciles: list[DecileResult] = field(default_factory=list)
    n_deciles: int = 10

    @property
    def n(self) -> int:
        return len(self.observations)

    @staticmethod
    def _stat(values: list[float] | np.ndarray) -> dict:
        arr = np.asarray(values, dtype=float)
        arr = arr[np.isfinite(arr)]
        if len(arr) < 2:
            return {"mean": 0.0, "t": 0.0, "hit": 0.0, "n": len(arr)}
        mean = float(arr.mean())
        se = arr.std(ddof=1) / np.sqrt(len(arr))
        return {
            "mean": mean,
            "t": float(mean / se) if _se_is_usable(se, mean) else 0.0,
            "hit": float((arr > 0).mean()),
            "n": len(arr),
        }

    def long_short(self, horizon: str = "car_20") -> dict:
        """En ust onluk EKSI en alt onluk — PEAD'in gercek olcusu.

        Mutlak seviyeler survivorship tasiyabilir; iki onluk arasindaki
        FARK bu bias'tan buyuk olcude aridir cunku ayni evrende, ayni
        donemde olculur.
        """
        if len(self.deciles) < 2:
            return {"mean": 0.0, "t": 0.0, "n": 0}
        # Ornek buyuklugu kapisi: min_per_decile nedeniyle dusurulen bir onluk
        # ham gozlemlerden geri getirilemez.
        kept = {d.decile for d in self.deciles}
        if self.n_deciles not in kept or 1 not in kept:
            return {"mean": 0.0, "t": 0.0, "n": 0}
        top = [
            getattr(o, horizon)
            for o in self.observations
            if self._decile_of(o) == self.n_deciles
        ]
        bottom = [
            getattr(o, horizon) for o in self.observations if self._decile_of(o) == 1
        ]
        if len(top) < 2 or len(bottom) < 2:
            return {"mean": 0.0, "t": 0.0, "n": 0}

        top_arr, bottom_arr = np.array(top), np.array(bottom)
        diff = top_arr.mean() - bottom_arr.mean()
        se = np.sqrt(
            top_arr.var(ddof=1) / len(top_arr) + bottom_arr.var(ddof=1) / len(bottom_arr)
        )
        return {
            "mean": float(diff),
            "t": float(diff / se) if _se_is_usable(se, float(diff)) else 0.0,
            "n": len(top) + len(bottom),
            "n_top": len(top),
            "n_bottom": len(bottom),
        }

    def _decile_of(self, observation: PeadObservation) -> int:
        return getattr(observation, "_decile", 0)

    @property
    def is_monotonic(self) -> bool:
        """CAR20, SUE onluklerinde DUZENLI artiyor mu?

        Tek bir onlugun pozitif cikmasi sanstir. Monotonluk bir olgudur.
        Katı monotonluk gercek veride beklenmez; Spearman korelasyonu
        ile olculur.
        """
        if len(self.deciles) < 5:
            return False
        from scipy import stats

        ranks = [d.decile for d in self.deciles]
        values = [d.car_20["mean"] for d in self.deciles]
        rho, p = stats.spearmanr(ranks, values)
        return bool(rho > 0.6 and p < 0.05)

    def monotonicity(self) -> tuple[float, float]:
        if len(self.deciles) < 3:
            return 0.0, 1.0
        from scipy import stats

        rho, p = stats.spearmanr(
            [d.decile for d in self.deciles], [d.car_20["mean"] for d in self.deciles]
        )
        return float(rho), float(p)

    def render(self) -> str:
        if not self.observations:
            return "PEAD: gozlem yok"

        lines = [
            f"PEAD — SUE onluklerine gore surukleme  (n={self.n:,})",
            "─" * 96,
            "  CAR = kumulatif anormal getiri, aciklama gunu HARIC (o gun bosluk, islenemez)",
            "─" * 96,
        ]
        lines += [d.render() for d in self.deciles]
        lines.append("─" * 96)

        for horizon, label in (("car_5", "5 gun"), ("car_20", "20 gun"), ("car_60", "60 gun")):
            ls = self.long_short(horizon)
            marker = "  <- ANLAMLI" if abs(ls["t"]) > 2.0 else ""
            lines.append(
                f"  LONG-SHORT (D{self.n_deciles} - D1), {label:<7s}: "
                f"%{ls['mean'] * 100:+.3f}  t={ls['t']:+.2f}  n={ls.get('n', 0):,}{marker}"
            )

        rho, p = self.monotonicity()
        lines.append(
            f"  Monotonluk (Spearman, CAR20): rho={rho:+.3f}  p={p:.4f}"
            + ("  <- SUE arttikca surukleme DUZENLI artiyor" if rho > 0.6 and p < 0.05 else "")
        )
        return "\n".join(lines)


def run_pead_study(
    surprises: list,  # list[EarningsSurprise]
    data: dict[str, pd.DataFrame],
    benchmark: pd.DataFrame,
    n_deciles: int = 10,
    min_per_decile: int = 20,
) -> PeadResult:
    """SUE onluklerine gore PEAD testi.

    Args:
        surprises: `fundamentals.EarningsSurprise` listesi.
        data: ticker -> gunluk mumlar.
        benchmark: endeks mumlari (beta duzeltmesi icin).
    """
    result = PeadResult(n_deciles=n_deciles)

    # Anormal getiri serilerini bir kez hesapla (pahali islem).
    abnormal_by_ticker: dict[str, tuple[dict, np.ndarray]] = {}
    for ticker, frame in data.items():
        if frame is None or len(frame) < 200:
            continue
        abnormal = compute_abnormal_returns(frame, benchmark)
        if abnormal.empty:
            continue
        days = pd.to_datetime(abnormal["ts"], utc=True).dt.date
        abnormal_by_ticker[ticker] = (
            {d: i for i, d in enumerate(days)},
            abnormal["abnormal"].to_numpy(),
        )

    for surprise in surprises:
        entry = abnormal_by_ticker.get(surprise.ticker)
        if entry is None or not np.isfinite(surprise.sue):
            continue
        index_of, series = entry

        i = _session_index(index_of, surprise.filed)
        if i is None or i + 61 >= len(series):
            continue

        result.observations.append(
            PeadObservation(
                ticker=surprise.ticker,
                filed=surprise.filed,
                sue=surprise.sue,
                surprise=surprise.surprise,
                event_day_car=float(series[i]),
                car_1=float(series[i + 1]),
                car_5=float(np.sum(series[i + 1 : i + 6])),
                car_20=float(np.sum(series[i + 1 : i + 21])),
                car_60=float(np.sum(series[i + 1 : i + 61])),
            )
        )

    _assign_deciles(result, min_per_decile)
    return result


def _assign_deciles(result: PeadResult, min_per_decile: int) -> None:
    """Gozlemleri SUE'ya gore onluklere ayirir."""
    if len(result.observations) < result.n_deciles * min_per_decile:
        return

    sues = np.array([o.sue for o in result.observations])
    edges = np.percentile(sues, np.linspace(0, 100, result.n_deciles + 1))

    buckets: dict[int, list[PeadObservation]] = {}
    for observation in result.observations:
        # searchsorted 1..n_deciles araligina kirpilir.
        decile = int(np.clip(np.searchsorted(edges[1:-1], observation.sue) + 1, 1, result.n_deciles))
        object.__setattr__(observation, "_decile", decile)
        buckets.setdefault(decile, []).append(observation)

    for decile in sorted(buckets):
        rows = buckets[decile]
        if len(rows) < min_per_decile:
            continue
        result.deciles.append(
            DecileResult(
                decile=decile,
                n=len(rows),
                mean_sue=float(np.mean([o.sue for o in rows])),
                car_5=PeadResult._stat([o.car_5 for o in rows]),
                car_20=PeadResult._stat([o.car_20 for o in rows]),
                car_60=PeadResult._stat([o.car_60 for o in rows]),
            )
        )
