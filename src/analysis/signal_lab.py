"""Kesitsel sinyal olcum motoru — tum aday sinyaller icin ORTAK.

NEDEN ORTAK BIR MOTOR:
  Uc farkli aday sinyal olculuyor (muhasebe anomalileri, iceriden
  alimlar, kisa satis hacmi) ve her biri icin ayri olcum kodu yazmak
  ayni hatalari uc kez yazmak demektir. Bu projede o tam olarak oldu:
  ileri bakis hatasi UC KEZ bagimsiz yazildi (bkz. session_lookup.py).

  Bu modul dogru olcumu BIR KEZ yazar. Aday sinyal yalnizca "tarih ->
  {ticker: skor}" uretir; disiplinin tamami burada uygulanir.

UYGULANAN DORT DISIPLIN:

  1. LOOK-AHEAD — getiri, sinyalin BILINDIGI gunden SONRAKI seansta
     baslar. Tarih eslemesi `session_lookup` uzerinden yapilir; veri
     penceresi disindaki tarih atlanir, yaklastirilmaz.

  2. PLASEBO — ayni tarihte, ayni buyuklukte, AYNI HAVUZDAN rastgele
     secilmis iki grup. Sinyal plaseboyu asmiyorsa olculen sey sinyale
     ait degildir. Havuzun ayni olmasi sarttir; farkli havuzdan secmek
     plaseboyu "rastgele secim" degil "farkli evren" yapar.

  3. ORTUSME — ufuk, dengeleme araligindan buyukse ardisik gozlemler
     bagimsiz DEGILDIR ve naif t-istatistigi sisirilmistir. Newey-West
     (1987) duzeltmesi uygulanir. Bu duzeltme olmadan tahakkuk
     anomalisi sahte bir kesif olarak raporlanacakti (t=3.68 -> 1.47).

  4. COKLU TEST — birden fazla sinyal denendiginde tek bir tanesinin
     "anlamli" cikmasi beklenendir. Bonferroni esigi raporlanir.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date

import numpy as np

from src.utils.session_lookup import session_index

log = logging.getLogger(__name__)

PriceBook = Mapping[str, tuple[list[date], np.ndarray]]
"""ticker -> (seans tarihleri, kapanis fiyatlari)"""

ScoreProvider = Callable[[date], dict[str, float]]
"""Bir tarihte BILINEN skorlari dondurur. Yuksek skor = beklenen iyi.

Bu fonksiyon look-ahead'den SORUMLUDUR: verilen tarihte gercekten
bilinebilecek veriyi kullanmalidir.
"""


def newey_west_t(values: np.ndarray, lags: int) -> float:
    """Ortusen gozlemler icin duzeltilmis t-istatistigi (Newey-West 1987).

        var_NW = gamma_0 + 2 * sum_k (1 - k/(L+1)) * gamma_k

    L, ortusme derecesi kadar secilir (ufuk / dengeleme araligi).
    """
    n = len(values)
    if n < 3:
        return 0.0
    deviations = values - values.mean()
    variance = float(deviations @ deviations) / n
    for k in range(1, min(lags, n - 1) + 1):
        gamma_k = float(deviations[k:] @ deviations[:-k]) / n
        variance += 2 * (1 - k / (lags + 1)) * gamma_k
    if variance <= 0:
        return 0.0
    return float(values.mean() / np.sqrt(variance / n))


def forward_return(
    prices: PriceBook, ticker: str, when: date, horizon_days: int,
    lookup_cache: dict | None = None,
) -> float | None:
    """Sinyal gununden SONRAKI seansta baslayan ileriye donuk getiri.

    Sinyal gununun kapanisindan girmek, o gun zaten olusmus tepkiyi
    yakalayabilecegimizi varsaymaktir — gerceklesemez.
    """
    entry = prices.get(ticker)
    if entry is None:
        return None
    dates, closes = entry

    if lookup_cache is None:
        lookup = {d: i for i, d in enumerate(dates)}
    else:
        cached = lookup_cache.get(ticker)
        if cached is None:
            cached = {d: i for i, d in enumerate(dates)}
            lookup_cache[ticker] = cached
        lookup = cached

    start = session_index(lookup, when)
    if start is None:
        return None
    start += 1
    end = start + horizon_days
    if end >= len(closes) or start >= len(closes) or closes[start] <= 0:
        return None
    return float(closes[end] / closes[start] - 1)


@dataclass
class SignalResult:
    """Bir aday sinyalin olcum sonucu."""

    name: str
    n_periods: int
    mean_long_short: float = 0.0
    mean_long: float = 0.0
    mean_short: float = 0.0
    t_naive: float = 0.0
    t_newey_west: float = 0.0
    t_vs_placebo: float = 0.0
    placebo_mean: float = 0.0
    sharpe: float = 0.0
    hit_rate: float = 0.0
    overlap: int = 1
    mean_names_long: float = 0.0
    series: list[float] = field(default_factory=list)

    def is_significant(self, n_tests: int = 1) -> bool:
        """Bonferroni duzeltmeli anlamlilik.

        n_tests, denenen TUM sinyallerin sayisidir — yalnizca raporlanan
        degil. Bu ayrim onemlidir: 20 sinyal deneyip en iyisini
        raporlamak, tek sinyal denemekle ayni sey degildir.
        """
        threshold = 2.0 + 0.5 * np.log2(max(n_tests, 1))
        return abs(self.t_vs_placebo) >= threshold and self.t_vs_placebo > 0

    def render(self) -> str:
        return (
            f"  {self.name:<26} {self.n_periods:>5} {self.overlap:>4}x "
            f"%{self.mean_long_short * 100:>8.3f} {self.t_naive:>8.2f} "
            f"{self.t_newey_west:>7.2f} {self.t_vs_placebo:>8.2f} "
            f"{self.sharpe:>7.2f} {self.mean_names_long:>6.0f}"
        )


def measure_signal(
    name: str,
    dates: list[date],
    score_provider: ScoreProvider,
    prices: PriceBook,
    horizon_days: int = 63,
    quantile: float = 0.2,
    min_names: int = 20,
    rebalance_every_days: int = 21,
    long_only_threshold: float | None = None,
    seed: int = 17,
) -> SignalResult:
    """Bir aday sinyali kesitsel uzun/kisa olarak olcer.

    Args:
        score_provider: tarih -> {ticker: skor}. Yuksek skor = beklenen iyi.
        long_only_threshold: verilirse, ust dilim yerine bu esigin
            ustundeki TUM semboller alinir. Olay tabanli sinyaller
            (iceriden alim gibi) icin uygundur: her tarihte sabit bir
            yuzde degil, olayin oldugu semboller alinmalidir.
    """
    rng = np.random.default_rng(seed)
    cache: dict = {}
    long_short: list[float] = []
    long_only: list[float] = []
    short_only: list[float] = []
    placebo: list[float] = []
    names_long: list[int] = []
    last_rebalance: date | None = None

    for day in dates:
        if last_rebalance and (day - last_rebalance).days < rebalance_every_days:
            continue
        scores = score_provider(day)
        if len(scores) < min_names:
            continue

        ordered = sorted(scores.items(), key=lambda kv: kv[1])
        if long_only_threshold is not None:
            longs = [t for t, v in ordered if v >= long_only_threshold]
            shorts = [t for t, v in ordered if v < long_only_threshold]
            if not longs or not shorts:
                continue
            k = len(longs)
        else:
            k = max(1, int(len(ordered) * quantile))
            shorts = [t for t, _ in ordered[:k]]
            longs = [t for t, _ in ordered[-k:]]

        long_returns = [
            r for r in (forward_return(prices, t, day, horizon_days, cache) for t in longs)
            if r is not None
        ]
        short_returns = [
            r for r in (forward_return(prices, t, day, horizon_days, cache) for t in shorts)
            if r is not None
        ]
        if not long_returns or not short_returns:
            continue
        if len(long_returns) < max(1, k // 2):
            continue

        long_mean = float(np.mean(long_returns))
        short_mean = float(np.mean(short_returns))
        long_short.append(long_mean - short_mean)
        long_only.append(long_mean)
        short_only.append(short_mean)
        names_long.append(len(long_returns))

        # PLASEBO: ayni tarih, ayni buyukluk, AYNI HAVUZ.
        #
        # SIRALAMA SART — TEKRARLANABILIRLIK:
        #   `scores` bir dict ve anahtarlari bir set'ten gelebiliyor.
        #   Python'un string hash'i CALISMALAR ARASINDA rastgelelenir
        #   (PYTHONHASHSEED), yani `list(scores)` her calistirmada
        #   FARKLI sirada gelir. Sabit tohumla bile plasebo secimi
        #   degisir.
        #
        #   Olculdu: ayni komut iki kez calistirildiginda iceriden alim
        #   sinyalinin plaseboya karsi t degeri 0.97 ve 1.82 cikti.
        #   Tekrarlanamayan bir olcum, dogrulanamaz demektir.
        pool = sorted(scores)
        n_long, n_short = len(longs), len(shorts)
        if len(pool) >= n_long + n_short:
            picks = rng.permutation(len(pool))
            fake_long = [pool[i] for i in picks[:n_long]]
            fake_short = [pool[i] for i in picks[n_long : n_long + n_short]]
            fl = [r for r in (forward_return(prices, t, day, horizon_days, cache) for t in fake_long) if r is not None]
            fs = [r for r in (forward_return(prices, t, day, horizon_days, cache) for t in fake_short) if r is not None]
            if fl and fs:
                placebo.append(float(np.mean(fl)) - float(np.mean(fs)))

        last_rebalance = day

    if not long_short:
        return SignalResult(name=name, n_periods=0)

    values = np.array(long_short)
    overlap = max(1, round(horizon_days / rebalance_every_days))

    std = values.std(ddof=1) if len(values) > 1 else 0.0
    t_naive = float(values.mean() / (std / np.sqrt(len(values)))) if std > 0 else 0.0
    t_nw = newey_west_t(values, lags=overlap - 1) if overlap > 1 else t_naive

    placebo_values = np.array(placebo) if placebo else np.array([0.0])
    if len(placebo_values) == len(values) and overlap > 1:
        t_vs_placebo = newey_west_t(values - placebo_values, lags=overlap - 1)
    elif len(placebo_values) == len(values):
        difference = values - placebo_values
        d_std = difference.std(ddof=1) if len(difference) > 1 else 0.0
        t_vs_placebo = (
            float(difference.mean() / (d_std / np.sqrt(len(difference))))
            if d_std > 0 else 0.0
        )
    else:
        t_vs_placebo = 0.0

    periods_per_year = 252 / horizon_days
    sharpe = float(values.mean() / std * np.sqrt(periods_per_year)) if std > 0 else 0.0

    return SignalResult(
        name=name, n_periods=len(values),
        mean_long_short=float(values.mean()),
        mean_long=float(np.mean(long_only)),
        mean_short=float(np.mean(short_only)),
        t_naive=t_naive, t_newey_west=t_nw, t_vs_placebo=t_vs_placebo,
        placebo_mean=float(placebo_values.mean()), sharpe=sharpe,
        hit_rate=float((values > 0).mean()), overlap=overlap,
        mean_names_long=float(np.mean(names_long)),
        series=values.tolist(),
    )


def header() -> str:
    return (
        f"  {'sinyal':<26} {'donem':>5} {'ortus':>5} {'uzun-kisa':>9} "
        f"{'t(naif)':>8} {'t(NW)':>7} {'t(pls)':>8} {'Sharpe':>7} {'isim':>6}\n"
        "  " + "-" * 92
    )


def correlation_matrix(results: list[SignalResult]) -> tuple[np.ndarray, list[str]]:
    """Sinyaller arasi korelasyon — BAGIMSIZLIK olcusu.

    Hedefe giden yol sinyal sayisi degil bagimsizligidir; korelasyon
    portfoy Sharpe'ina TAVAN koyar (bkz. target_seeker).
    """
    usable = [r for r in results if r.n_periods > 5]
    n = len(usable)
    matrix = np.eye(n)
    for i in range(n):
        for j in range(i + 1, n):
            length = min(len(usable[i].series), len(usable[j].series))
            if length < 5:
                continue
            rho = float(np.corrcoef(usable[i].series[:length], usable[j].series[:length])[0, 1])
            matrix[i, j] = matrix[j, i] = rho
    return matrix, [r.name for r in usable]
