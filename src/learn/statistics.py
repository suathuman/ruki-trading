"""Istatistiksel yargilama (Bolum 16.2 adim 6) — EN KRITIK MODUL.

Bolum 16.3'un tek paragrafi bu dosyanin varlik sebebi:

  "500 hipotez test edersen, p<0.05 esiginde SAF SANSLA ~25 tanesi
   'harika' gorunur. Duzeltme yapmazsan Ruki kendini 25 kere kandirir ve
   bunu ancak GERCEK PARAYLA ogrenirsin. Deflated Sharpe Ratio tam bu
   sorun icin var."

Deflated Sharpe Ratio (Bailey & Lopez de Prado, 2014) uc seyi birden
duzeltir:
  1. Coklu test: kac hipotez denendi?
  2. Getiri dagiliminin carpikligi ve basikligi (finansal getiriler
     normal degildir; sisman kuyruklar Sharpe'i sisirir)
  3. Ornek uzunlugu

Bolum 16.4'un dürüst beklentisi: "150 hipotezden 3-8 tanesi hayatta
kalir. Bu DOGRU sonuctur, basarisizlik degil. 150'sini de geciren bir
sistem, KIRIK bir sistemdir."
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from scipy import stats

# Euler-Mascheroni sabiti — beklenen maksimum Sharpe hesabinda kullanilir.
EULER_MASCHERONI = 0.5772156649015329


@dataclass(frozen=True)
class SharpeStats:
    """Bir getiri serisinin Sharpe istatistikleri."""

    sharpe: float
    n_observations: int
    skewness: float
    kurtosis: float
    periods_per_year: int = 252

    @property
    def annualized(self) -> float:
        return self.sharpe * math.sqrt(self.periods_per_year)

    @property
    def standard_error(self) -> float:
        """Sharpe'in standart hatasi (Lo, 2002).

        Carpiklik ve basiklik duzeltmeli: sisman kuyruklu bir seride
        naif standart hata Sharpe'in guvenilirligini abartir.
        """
        n = self.n_observations
        if n < 2:
            return float("inf")
        variance = (
            1
            - self.skewness * self.sharpe
            + ((self.kurtosis - 1) / 4) * self.sharpe**2
        ) / (n - 1)
        return math.sqrt(max(variance, 1e-12))


def sharpe_stats(returns: list[float] | np.ndarray, periods_per_year: int = 252) -> SharpeStats:
    """Getiri serisinden Sharpe ve dagilim momentlerini hesaplar."""
    arr = np.asarray(returns, dtype=float)
    arr = arr[np.isfinite(arr)]
    n = len(arr)
    if n < 2:
        return SharpeStats(0.0, n, 0.0, 3.0, periods_per_year)
    sd = arr.std(ddof=1)
    if sd == 0:
        return SharpeStats(0.0, n, 0.0, 3.0, periods_per_year)
    return SharpeStats(
        sharpe=float(arr.mean() / sd),
        n_observations=n,
        skewness=float(stats.skew(arr)),
        # fisher=False: normal dagilimda 3 doner (Lo formulunun bekledigi olcek).
        kurtosis=float(stats.kurtosis(arr, fisher=False)),
        periods_per_year=periods_per_year,
    )


def expected_max_sharpe(n_trials: int, variance_of_trials: float) -> float:
    """N bagimsiz denemede SANS ESERI beklenen maksimum Sharpe.

    Bailey & Lopez de Prado (2014). Sezgi: 500 rastgele strateji test
    edersen, en iyisi sirf sans yuzunden pozitif ve etkileyici bir
    Sharpe gosterir. Bu fonksiyon o "sans esigini" hesaplar; gercek bir
    stratejinin onu ASMASI gerekir.

    OLCEK UYARISI — `variance_of_trials` varsayilan DEGERI YOKTUR ve
    olmamalidir. Bu deger, DENENEN HIPOTEZLERIN Sharpe dagiliminin
    varyansidir; ayni olcekte (donem basi, yillik degil) olmalidir.

    1.0 gibi keyfi bir sabit vermek, gunluk getirilerle calisirken sans
    esigini ~3.0 gibi ulasilamaz bir yere koyar ve GERCEK edge tasiyan
    hipotezleri de eler. Esigi dogru kalibre etmenin tek yolu, test
    edilen hipotez havuzunun kendi Sharpe varyansini olcmektir
    (`trial_variance_from_sharpes`).
    """
    if n_trials <= 1:
        return 0.0
    sd = math.sqrt(max(variance_of_trials, 1e-12))
    # Gumbel yaklasimi
    term1 = (1 - EULER_MASCHERONI) * stats.norm.ppf(1 - 1.0 / n_trials)
    term2 = EULER_MASCHERONI * stats.norm.ppf(1 - 1.0 / (n_trials * math.e))
    return sd * (term1 + term2)


@dataclass(frozen=True)
class DeflatedSharpeResult:
    """Coklu test duzeltmesi sonrasi karar."""

    observed_sharpe: float
    benchmark_sharpe: float
    deflated_probability: float
    n_trials: int
    n_observations: int
    skewness: float
    kurtosis: float
    threshold: float = 0.95

    @property
    def is_significant(self) -> bool:
        """Sans esigini gecti mi?

        `deflated_probability`, gozlenen Sharpe'in coklu test sans
        esigini ASMA olasiligidir. 0.95 esigi kasitli olarak serttir:
        Bolum 16.4'e gore 150 hipotezden 3-8'i hayatta kalmali.
        """
        return self.deflated_probability >= self.threshold

    def verdict(self) -> str:
        if self.is_significant:
            return (
                f"HAYATTA KALDI: Sharpe {self.observed_sharpe:.3f}, "
                f"{self.n_trials} denemenin sans esigi {self.benchmark_sharpe:.3f}, "
                f"DSR {self.deflated_probability:.3f}"
            )
        return (
            f"REDDEDILDI: Sharpe {self.observed_sharpe:.3f} vs sans esigi "
            f"{self.benchmark_sharpe:.3f} ({self.n_trials} deneme), "
            f"DSR {self.deflated_probability:.3f} < {self.threshold}"
        )


def trial_variance_from_sharpes(sharpes: list[float]) -> float:
    """Denenen hipotezlerin Sharpe varyansi — DSR'nin dogru olcegi.

    Bu deger tahmin edilmez, OLCULUR: kitlesel backtest (validate.py)
    tum hipotezlerin Sharpe'ini zaten hesaplar; varyansi oradan gelir.
    """
    arr = np.asarray([s for s in sharpes if np.isfinite(s)], dtype=float)
    if len(arr) < 2:
        return 0.0
    return float(arr.var(ddof=1))


def deflated_sharpe_ratio(
    returns: list[float] | np.ndarray,
    n_trials: int,
    variance_of_trials: float,
    threshold: float = 0.95,
    periods_per_year: int = 252,
) -> DeflatedSharpeResult:
    """Deflated Sharpe Ratio (Bailey & Lopez de Prado, 2014).

    Args:
        returns: hipotezin urettigi islem/donem getirileri.
        n_trials: KAC hipotez denendi. Bu sayiyi dogru vermek sarttir;
            dusuk vermek testi kolaylastirmak demektir ve sistemin kendi
            kendini kandirmasinin en kolay yoludur.
        variance_of_trials: denenen hipotezlerin Sharpe VARYANSI, getiri
            serisiyle ayni olcekte (donem basi). Zorunlu parametre —
            `trial_variance_from_sharpes` ile havuzdan olculur.
    """
    st = sharpe_stats(returns, periods_per_year)
    benchmark = expected_max_sharpe(n_trials, variance_of_trials)

    if st.n_observations < 2 or st.standard_error == float("inf"):
        return DeflatedSharpeResult(
            st.sharpe, benchmark, 0.0, n_trials, st.n_observations,
            st.skewness, st.kurtosis, threshold,
        )

    z = (st.sharpe - benchmark) / st.standard_error
    probability = float(stats.norm.cdf(z))
    return DeflatedSharpeResult(
        observed_sharpe=round(st.sharpe, 6),
        benchmark_sharpe=round(benchmark, 6),
        deflated_probability=round(probability, 6),
        n_trials=n_trials,
        n_observations=st.n_observations,
        skewness=round(st.skewness, 4),
        kurtosis=round(st.kurtosis, 4),
        threshold=threshold,
    )


# ---------------------------------------------------------------------------
# Alternatif coklu test duzeltmeleri
# ---------------------------------------------------------------------------


def bonferroni_threshold(alpha: float, n_trials: int) -> float:
    """En muhafazakar duzeltme: alfa / N."""
    return alpha / max(n_trials, 1)


def benjamini_hochberg(p_values: list[float], alpha: float = 0.05) -> list[bool]:
    """Yanlis kesif orani (FDR) kontrolu.

    Bonferroni'den daha az muhafazakar: "kesiflerin en fazla %alfa'si
    yanlis olsun" der, "hic yanlis olmasin" demez. Cok sayida hipotezde
    Bonferroni her seyi eledigi icin pratik alternatif budur.
    """
    n = len(p_values)
    if n == 0:
        return []
    order = np.argsort(p_values)
    sorted_p = np.asarray(p_values)[order]
    thresholds = alpha * (np.arange(1, n + 1) / n)
    passed = sorted_p <= thresholds
    # En buyuk gecen indekse kadar hepsi kabul edilir.
    last = np.where(passed)[0]
    cutoff = last.max() if len(last) else -1
    result = np.zeros(n, dtype=bool)
    if cutoff >= 0:
        result[order[: cutoff + 1]] = True
    return result.tolist()


@dataclass
class HypothesisVerdict:
    """Bir hipotezin tam yargilama sonucu (Bolum 16.2 adim 6)."""

    name: str
    sample_size: int
    profit_factor: float
    sharpe: float
    deflated: DeflatedSharpeResult | None
    passed: bool
    rejection_reason: str | None = None
    details: dict = field(default_factory=dict)

    def as_rejection_record(self, tested_at: str) -> dict:
        """Bolum 16.5 reddedilenler arsivi formati."""
        return {
            "isim": self.name,
            "test_tarihi": tested_at,
            "ornek_sayisi": self.sample_size,
            "profit_factor": round(self.profit_factor, 4),
            "sharpe": round(self.sharpe, 4),
            "deflated_sharpe": round(self.deflated.deflated_probability, 4) if self.deflated else None,
            "red_sebebi": self.rejection_reason,
            "tekrar_test_edilebilir_kosul": self.details.get("retest_condition"),
        }


def judge_hypothesis(
    name: str,
    returns: list[float],
    profit_factor: float,
    n_trials: int,
    variance_of_trials: float,
    min_sample: int = 200,
    min_profit_factor: float = 1.3,
    dsr_threshold: float = 0.95,
) -> HypothesisVerdict:
    """Bolum 16.2 adim 6'nin tam kontrol listesi.

      - Ornek >= 200 vaka?
      - Profit factor > 1.3?
      - COKLU TEST DUZELTMESI: Deflated Sharpe Ratio

    `variance_of_trials` cagiran tarafindan OLCULEREK verilir; bkz.
    `trial_variance_from_sharpes`.

    Uc kosul da saglanmazsa hipotez REDDEDILIR ve gerekcesiyle arsive
    yazilir (Bolum 16.5).
    """
    n = len(returns)
    st = sharpe_stats(returns)

    if n < min_sample:
        return HypothesisVerdict(
            name, n, profit_factor, st.sharpe, None, False,
            f"ornek {n} < minimum {min_sample}",
            {"retest_condition": f"ornek {min_sample}'e ulastiginda"},
        )

    if profit_factor <= min_profit_factor:
        return HypothesisVerdict(
            name, n, profit_factor, st.sharpe, None, False,
            f"profit factor {profit_factor:.3f} <= {min_profit_factor}",
            {"retest_condition": "maliyetlerin daha dusuk oldugu enstrumanlarda"},
        )

    deflated = deflated_sharpe_ratio(
        returns, n_trials, variance_of_trials, threshold=dsr_threshold
    )
    if not deflated.is_significant:
        return HypothesisVerdict(
            name, n, profit_factor, st.sharpe, deflated, False,
            f"coklu test duzeltmesi: {deflated.verdict()}",
            {"retest_condition": "bagimsiz bir donemde tekrar test edilirse"},
        )

    return HypothesisVerdict(name, n, profit_factor, st.sharpe, deflated, True)
