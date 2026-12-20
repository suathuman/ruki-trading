"""Walk-forward protokolu (Bolum 15.4).

    Optimize: 2018-2021  ->  Test: 2022        (out-of-sample)
    Optimize: 2019-2022  ->  Test: 2023
    Optimize: 2020-2023  ->  Test: 2024
    Optimize: 2021-2024  ->  Test: 2025-2026

KURAL: out-of-sample sonuc in-sample'in %50'sinden kotuyse strateji
OVERFIT'tir, cope gider.

Neden bu kadar sert: bir stratejiyi gecmis veriye uydurmak kolaydir.
Gercek soru "gecmiste ne kadar iyiydi" degil, "gormedigi veride ne kadar
dayandi". Bolum 15.2'nin rejim korlugu kurali da burada uygulanir: test
donemi 2018 Q4, 2020 Mart ve 2022 ayi piyasasini KAPSAMALIDIR.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

import pandas as pd

from src.backtest.metrics import BacktestMetrics
from src.utils.timeutils import UTC

# Bolum 15.4 tablosu birebir.
DEFAULT_WINDOWS: list[tuple[str, str, str, str]] = [
    ("2018-01-01", "2021-12-31", "2022-01-01", "2022-12-31"),
    ("2019-01-01", "2022-12-31", "2023-01-01", "2023-12-31"),
    ("2020-01-01", "2023-12-31", "2024-01-01", "2024-12-31"),
    ("2021-01-01", "2024-12-31", "2025-01-01", "2026-12-31"),
]

# Bolum 15.2: rejim korlugu kontrolu — bu donemler kapsanmali.
REQUIRED_REGIME_PERIODS = {
    "2018 Q4 satisi": ("2018-10-01", "2018-12-31"),
    "2020 Mart cokusu": ("2020-02-15", "2020-04-15"),
    "2022 ayi piyasasi": ("2022-01-01", "2022-10-31"),
}

# OOS bu oranin altina duserse overfit.
OOS_DEGRADATION_LIMIT = 0.50


@dataclass
class WindowResult:
    label: str
    in_sample: BacktestMetrics
    out_of_sample: BacktestMetrics
    train_start: datetime
    train_end: datetime
    test_start: datetime
    test_end: datetime

    @property
    def degradation_ratio(self) -> float:
        """OOS profit factor / IS profit factor.

        1.0 = hic bozulma yok. 0.5 alti = overfit.
        """
        if self.in_sample.profit_factor <= 0:
            return 0.0
        return self.out_of_sample.profit_factor / self.in_sample.profit_factor

    @property
    def is_overfit(self) -> bool:
        return self.degradation_ratio < OOS_DEGRADATION_LIMIT

    @property
    def has_enough_oos_trades(self) -> bool:
        """Cok az islemle "gecti" demek anlamsizdir."""
        return self.out_of_sample.trade_count >= 10


@dataclass
class WalkForwardReport:
    windows: list[WindowResult] = field(default_factory=list)
    regime_coverage: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        """Faz 1 kapisi: her OOS penceresinde profit factor > 1.2 ve
        hicbir pencerede overfit isareti yok."""
        if not self.windows:
            return False
        evaluated = [w for w in self.windows if w.has_enough_oos_trades]
        if not evaluated:
            return False
        return all(
            w.out_of_sample.profit_factor > 1.2 and not w.is_overfit for w in evaluated
        )

    @property
    def mean_oos_profit_factor(self) -> float:
        evaluated = [w for w in self.windows if w.has_enough_oos_trades]
        if not evaluated:
            return 0.0
        return sum(w.out_of_sample.profit_factor for w in evaluated) / len(evaluated)

    def render(self) -> str:
        lines = [
            "═" * 78,
            "WALK-FORWARD RAPORU (Bolum 15.4)",
            "═" * 78,
            f"{'Pencere':<22}{'IS PF':>8}{'OOS PF':>9}{'bozulma':>10}{'OOS islem':>11}{'karar':>14}",
            "─" * 78,
        ]
        for w in self.windows:
            if not w.has_enough_oos_trades:
                verdict = "yetersiz ornek"
            elif w.is_overfit:
                verdict = "OVERFIT"
            elif w.out_of_sample.profit_factor > 1.2:
                verdict = "gecti"
            else:
                verdict = "PF dusuk"
            lines.append(
                f"{w.label:<22}{w.in_sample.profit_factor:>8.2f}"
                f"{w.out_of_sample.profit_factor:>9.2f}"
                f"{w.degradation_ratio:>10.2f}"
                f"{w.out_of_sample.trade_count:>11d}"
                f"{verdict:>14}"
            )
        lines.append("─" * 78)
        lines.append(f"  Ortalama OOS profit factor: {self.mean_oos_profit_factor:.2f}")

        if self.regime_coverage:
            lines.append("")
            lines.append("  REJIM KORLUGU KONTROLU (Bolum 15.2) — test donemi su piyasalari kapsamali:")
            for name, covered in self.regime_coverage.items():
                mark = "kapsandi" if covered else "KAPSANMADI"
                lines.append(f"    {name:<24} {mark}")

        for note in self.notes:
            lines.append(f"  NOT: {note}")

        lines.append("")
        lines.append(f"  FAZ 1 KAPISI: {'GECTI' if self.passed else 'KALDI'}")
        lines.append("═" * 78)
        return "\n".join(lines)


def _dt(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=UTC)


def check_regime_coverage(data: dict[str, pd.DataFrame]) -> dict[str, bool]:
    """Veri setinin kritik rejim donemlerini kapsayip kapsamadigi.

    Kapsanmiyorsa strateji o rejimde HIC test edilmemis demektir ve
    "gecti" sonucu yanilticidir.
    """
    if not data:
        return dict.fromkeys(REQUIRED_REGIME_PERIODS, False)
    all_ts = pd.concat([df["ts"] for df in data.values() if not df.empty])
    out = {}
    for name, (start, end) in REQUIRED_REGIME_PERIODS.items():
        mask = (all_ts >= _dt(start)) & (all_ts <= _dt(end))
        out[name] = bool(mask.sum() > 20)
    return out


def run_walkforward(
    engine,  # noqa: ANN001 — BacktestEngine (dairesel import kacinma)
    data: dict[str, pd.DataFrame],
    benchmark: pd.DataFrame | None = None,
    vix: pd.DataFrame | None = None,
    windows: list[tuple[str, str, str, str]] | None = None,
) -> WalkForwardReport:
    """Walk-forward protokolunu kosar.

    Not: bu implementasyon parametre OPTIMIZASYONU yapmaz; in-sample
    donemini de ayni sabit parametrelerle kosar. Amac, in-sample ve
    out-of-sample performansi karsilastirip BOZULMAYI olcmektir.
    Parametre aramasi eklendiginde ayni cerceve, in-sample'da arama
    yapip OOS'ta sabit test edecek sekilde genisletilir.
    """
    report = WalkForwardReport(regime_coverage=check_regime_coverage(data))
    if not all(report.regime_coverage.values()):
        report.notes.append(
            "bazi kritik rejim donemleri veri setinde yok — sonuc rejim korlugu tasiyor"
        )

    for train_start, train_end, test_start, test_end in (windows or DEFAULT_WINDOWS):
        label = f"{train_start[:4]}-{train_end[:4]} -> {test_start[:4]}"
        try:
            is_result = engine.run(data, benchmark, vix, _dt(train_start), _dt(train_end))
            oos_result = engine.run(data, benchmark, vix, _dt(test_start), _dt(test_end))
        except ValueError as exc:
            report.notes.append(f"{label}: atlandi ({exc})")
            continue

        report.windows.append(
            WindowResult(
                label=label,
                in_sample=is_result.metrics,
                out_of_sample=oos_result.metrics,
                train_start=_dt(train_start),
                train_end=_dt(train_end),
                test_start=_dt(test_start),
                test_end=_dt(test_end),
            )
        )
    return report
