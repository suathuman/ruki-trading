"""Guven kalibrasyonu (Bolum 12.3a).

Ruki "%70 eminim" dediginde gercekten 100 kerenin 70'inde hakli olmali.
Aksi halde guven skoru sadece bir sayidir ve onu kaldiraca baglamak,
sistemin kendi kendini kandirmasini para ile carpmaktir.

KURAL (Bolum 12.3a): en az 200 kapanmis islemde kalibrasyon ispatlanana
kadar guven skoru kaldiraca HIC dokunmaz. Bu modul o kilidin bekcisidir.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


@dataclass(frozen=True)
class ReliabilityBin:
    """Guvenilirlik diyagraminin bir kovasi."""

    lower: float
    upper: float
    count: int
    mean_predicted: float
    observed_frequency: float

    @property
    def gap(self) -> float:
        """Tahmin ile gerceklesen arasindaki fark. Pozitif = asiri guven."""
        return self.mean_predicted - self.observed_frequency


@dataclass(frozen=True)
class CalibrationResult:
    n: int
    brier: float
    brier_baseline: float
    bins: list[ReliabilityBin] = field(default_factory=list)
    min_required: int = 200

    @property
    def is_unlocked(self) -> bool:
        """Guven skoru kaldiraca dokunabilir mi?

        Uc sart birlikte: yeterli ornek, rastgeleden iyi Brier ve
        sistematik asiri guven olmamasi.
        """
        if self.n < self.min_required:
            return False
        if self.brier >= self.brier_baseline:
            return False
        return self.max_overconfidence <= 0.15

    @property
    def skill_score(self) -> float:
        """Brier Skill Score: 1 = mukemmel, 0 = referansla ayni, <0 = daha kotu."""
        if self.brier_baseline <= 0:
            return 0.0
        return 1.0 - (self.brier / self.brier_baseline)

    @property
    def max_overconfidence(self) -> float:
        """En kotu kovadaki asiri guven. Sadece POZITIF fark cezalandirilir.

        Asiri alcakgonulluluk (tahmin < gerceklesen) tehlikeli degildir;
        asiri guven kaldiraca baglandiginda tehlikelidir.
        """
        meaningful = [b for b in self.bins if b.count >= 10]
        if not meaningful:
            return 1.0
        return max(0.0, max(b.gap for b in meaningful))

    @property
    def lock_reason(self) -> str | None:
        if self.n < self.min_required:
            return f"kalibrasyon kilitli: {self.n}/{self.min_required} kapanmis islem"
        if self.brier >= self.brier_baseline:
            return f"Brier {self.brier:.4f} >= referans {self.brier_baseline:.4f} (rastgeleden iyi degil)"
        if self.max_overconfidence > 0.15:
            return f"sistematik asiri guven {self.max_overconfidence:.2f} > 0.15"
        return None

    def summary(self) -> str:
        state = "ACIK" if self.is_unlocked else "KILITLI"
        return f"Brier {self.brier:.4f} (n={self.n}) skill={self.skill_score:+.3f} — kaldirac kilidi: {state}"


def brier_score(predictions: list[float], outcomes: list[int]) -> float:
    """Brier skoru: mean((tahmin - gerceklesen)^2).

    0.0 = mukemmel, 0.25 = surekli %50 diyen bir sistem.
    """
    if len(predictions) != len(outcomes):
        raise ValueError("tahmin ve sonuc sayisi esit olmali")
    if not predictions:
        return float("nan")
    p = np.asarray(predictions, dtype=float)
    o = np.asarray(outcomes, dtype=float)
    if np.any((p < 0) | (p > 1)):
        raise ValueError("tahminler 0..1 araliginda olmali")
    if np.any((o != 0) & (o != 1)):
        raise ValueError("sonuclar 0 veya 1 olmali")
    return float(np.mean((p - o) ** 2))


def reliability_diagram(
    predictions: list[float], outcomes: list[int], n_bins: int = 10
) -> list[ReliabilityBin]:
    """Guvenilirlik diyagrami kovalari."""
    if not predictions:
        return []
    p = np.asarray(predictions, dtype=float)
    o = np.asarray(outcomes, dtype=float)
    edges = np.linspace(0.0, 1.0, n_bins + 1)
    bins: list[ReliabilityBin] = []
    for i in range(n_bins):
        lo, hi = edges[i], edges[i + 1]
        mask = (p >= lo) & (p < hi) if i < n_bins - 1 else (p >= lo) & (p <= hi)
        count = int(mask.sum())
        if count == 0:
            continue
        bins.append(
            ReliabilityBin(
                lower=float(lo),
                upper=float(hi),
                count=count,
                mean_predicted=float(p[mask].mean()),
                observed_frequency=float(o[mask].mean()),
            )
        )
    return bins


def evaluate_calibration(
    predictions: list[float], outcomes: list[int], min_required: int = 200, n_bins: int = 10
) -> CalibrationResult:
    """Tam kalibrasyon degerlendirmesi.

    Referans (baseline) Brier, "her zaman taban oraninı soyle" diyen
    bilgisiz bir tahmincinin skorudur. Bunu gecemeyen bir guven skoru
    hicbir bilgi tasimiyor demektir.
    """
    n = len(predictions)
    if n == 0:
        return CalibrationResult(0, float("nan"), float("nan"), [], min_required)

    b = brier_score(predictions, outcomes)
    base_rate = float(np.mean(outcomes))
    baseline = brier_score([base_rate] * n, outcomes)
    return CalibrationResult(
        n=n,
        brier=round(b, 6),
        brier_baseline=round(baseline, 6),
        bins=reliability_diagram(predictions, outcomes, n_bins),
        min_required=min_required,
    )


def confidence_multiplier(
    confidence: float, calibration: CalibrationResult, band: tuple[float, float]
) -> float:
    """Guveni kaldirac carpanina cevirir (Bolum 12.2, 12.3a).

    Kalibrasyon ispatlanmadiysa HER ZAMAN 1.0 doner — yani guven
    kaldiraca DOKUNMAZ. Bu, spesifikasyondaki en sert kurallardan biri
    ve burasi tek uygulama noktasi.
    """
    if not calibration.is_unlocked:
        return 1.0
    lo, hi = band
    # 0.5 guven -> notr (1.0); asagisi kirpar, yukarisi artirir.
    normalised = max(0.0, min(1.0, (confidence - 0.5) / 0.5))
    if confidence >= 0.5:
        return 1.0 + (hi - 1.0) * normalised
    return lo + (1.0 - lo) * (confidence / 0.5)
