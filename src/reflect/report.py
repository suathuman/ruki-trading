"""Reflect raporu (Bolum 17.9).

Hedef cikti formati spesifikasyonda birebir verilmis:

    RUKI HAFTALIK RAPOR — 2026-10-12
    ────────────────────────────────
    Islem: 6 (4 kazanc, 2 kayip)
    Net PnL: +38.20 $ (%1.9)
    Odenen spread: 6.10 $  ← PnL'in %16'si
    Drawdown: %0 (tepede)

    Hata dagilimi: A:0  B:1  C:0  D:0  E:1
    → B kategorisindeki kayip: mean_reversion trend rejiminde
      tetiklendi. Rejim filtresi adayi (ornek 12/30, henuz aksiyon yok)

    Kalibrasyon: Brier 0.19 (n=47)  ← 200'e kadar kaldirac kilitli
    Alfa ayristirma: getirinin %60'i piyasa betasi, %40'i strateji

    Aktif hipotez adaylari: 3 (hicbiri esigi gecmedi)

Raporun tonu KASITLI olarak sogukkanlidir: iyi hafta kutlanmaz, kotu
hafta dramatize edilmez. Rapor bir karar destegi, bir duygu araci degil.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from src.backtest.metrics import TradeRecord
from src.reflect.attribution import PortfolioAttribution
from src.reflect.clustering import ClusterReport
from src.reflect.counterfactual import CounterfactualReport
from src.reflect.taxonomy import Classification, ErrorCategory, distribution
from src.signals.calibration import CalibrationResult
from src.utils.timeutils import DISPLAY_TZ, ensure_utc, now_utc


@dataclass
class ReflectReport:
    """Bir donemin tam Reflect ciktisi."""

    period_start: datetime
    period_end: datetime
    trades: list[TradeRecord] = field(default_factory=list)
    classifications: list[Classification] = field(default_factory=list)
    calibration: CalibrationResult | None = None
    attribution: PortfolioAttribution | None = None
    clusters: ClusterReport | None = None
    counterfactuals: CounterfactualReport | None = None
    equity_start: float = 0.0
    equity_end: float = 0.0
    peak_equity: float = 0.0
    strategy_regime_matrix: dict = field(default_factory=dict)
    open_hypotheses: int = 0
    parameter_change_allowed: bool = False
    parameter_change_reason: str = ""

    # ---- turetilmis ----

    @property
    def wins(self) -> int:
        return sum(1 for t in self.trades if t.pnl_usd > 0)

    @property
    def losses(self) -> int:
        return sum(1 for t in self.trades if t.pnl_usd < 0)

    @property
    def net_pnl(self) -> float:
        return sum(t.pnl_usd for t in self.trades)

    @property
    def net_pnl_pct(self) -> float:
        return self.net_pnl / self.equity_start if self.equity_start > 0 else 0.0

    @property
    def spread_paid(self) -> float:
        return sum(t.spread_usd for t in self.trades)

    @property
    def spread_share_of_pnl(self) -> float:
        """Odenen spreadin PnL'e orani.

        Bolum 3.3'un somut karsiligi: bu oran buyudukce islem frekansi
        edge'i yiyor demektir.
        """
        return self.spread_paid / abs(self.net_pnl) if abs(self.net_pnl) > 1e-9 else 0.0

    @property
    def drawdown_pct(self) -> float:
        if self.peak_equity <= 0:
            return 0.0
        return max(0.0, (self.peak_equity - self.equity_end) / self.peak_equity)

    @property
    def error_distribution(self) -> dict[str, int]:
        return distribution(self.classifications)

    def render(self, title: str = "RUKI HAFTALIK RAPOR") -> str:
        local_date = ensure_utc(self.period_end).astimezone(DISPLAY_TZ).date()
        lines = [
            f"{title} — {local_date}",
            "─" * 52,
            f"Islem: {len(self.trades)} ({self.wins} kazanc, {self.losses} kayip)",
            f"Net PnL: {self.net_pnl:+.2f} $ (%{self.net_pnl_pct * 100:.1f})",
        ]

        if self.spread_paid > 0:
            share = (
                f"  ← PnL'in %{self.spread_share_of_pnl * 100:.0f}'i"
                if abs(self.net_pnl) > 1e-9
                else ""
            )
            lines.append(f"Odenen spread: {self.spread_paid:.2f} ${share}")

        dd = self.drawdown_pct
        lines.append(f"Drawdown: %{dd * 100:.1f}" + (" (tepede)" if dd < 1e-9 else ""))
        lines.append("")

        # --- hata taksonomisi ---
        dist = self.error_distribution
        lines.append(
            "Hata dagilimi: " + "  ".join(f"{k}:{v}" for k, v in dist.items())
        )
        lines.extend(self._taxonomy_notes())

        # --- E kategorisi vurgusu ---
        if dist["E"] > 0:
            lines.append(
                f"→ {dist['E']} islem E kategorisinde (dogru karar, kotu sonuc): "
                "HICBIR PARAMETRE DEGISMEZ"
            )
        lines.append("")

        # --- kalibrasyon ---
        if self.calibration is not None and self.calibration.n > 0:
            c = self.calibration
            suffix = (
                f"  ← {c.min_required}'e kadar kaldirac kilitli"
                if not c.is_unlocked
                else "  ← kalibrasyon ispatlandi, guven kaldiraca baglanabilir"
            )
            lines.append(f"Kalibrasyon: Brier {c.brier:.2f} (n={c.n}){suffix}")

        # --- alfa ayristirma ---
        if self.attribution is not None and self.attribution.n_trades > 0:
            a = self.attribution
            lines.append(
                f"Alfa ayristirma: getirinin %{a.market_share * 100:.0f}'i piyasa betasi, "
                f"%{a.alpha_share * 100:.0f}'i strateji"
            )
            if a.total_return > 0 and a.alpha_share < 0.3:
                lines.append(
                    "  UYARI: boga piyasasinda her strateji dahi gorunur (Bolum 17.4)"
                )

        # --- strateji x rejim matrisi ---
        if self.strategy_regime_matrix:
            lines.append("")
            lines.append("Strateji x rejim (profit factor) — Bolum 17.8:")
            regimes = sorted({r for v in self.strategy_regime_matrix.values() for r in v})
            lines.append("  " + " " * 18 + "".join(f"{r:>11s}" for r in regimes))
            for strat, cells in sorted(self.strategy_regime_matrix.items()):
                row = "".join(
                    f"{cells[r]['profit_factor']:>11.2f}" if r in cells else f"{'-':>11s}"
                    for r in regimes
                )
                lines.append(f"  {strat:<18s}{row}")

        # --- hipotezler ---
        lines.append("")
        total_hyp = self.open_hypotheses
        if self.clusters is not None:
            total_hyp += len(self.clusters.actionable)
        if self.counterfactuals is not None:
            total_hyp += len(self.counterfactuals.meaningful)
        lines.append(
            f"Aktif hipotez adaylari: {total_hyp}"
            + (" (hicbiri esigi gecmedi)" if total_hyp else "")
        )

        # --- parametre degisikligi kapisi ---
        lines.append("")
        verdict = "IZIN VAR" if self.parameter_change_allowed else "IZIN YOK"
        lines.append(f"Parametre degisikligi: {verdict} — {self.parameter_change_reason}")

        return "\n".join(lines)

    def _taxonomy_notes(self) -> list[str]:
        """A-E kategorilerindeki kayiplar icin kisa aciklamalar."""
        out: list[str] = []
        for category in (ErrorCategory.A, ErrorCategory.B, ErrorCategory.C, ErrorCategory.D):
            matching = [c for c in self.classifications if c.category is category]
            if not matching:
                continue
            example = matching[0]
            out.append(
                f"→ {category.value} kategorisindeki kayip: {example.rationale}. "
                f"{category.action} (ornek {len(matching)}/30"
                + (", henuz aksiyon yok" if len(matching) < 30 else ", esik gecildi")
                + ")"
            )
        return out

    def to_dict(self) -> dict:
        return {
            "period_start": self.period_start.isoformat(),
            "period_end": self.period_end.isoformat(),
            "trades": len(self.trades),
            "wins": self.wins,
            "losses": self.losses,
            "net_pnl_usd": round(self.net_pnl, 2),
            "net_pnl_pct": round(self.net_pnl_pct, 4),
            "spread_paid_usd": round(self.spread_paid, 2),
            "drawdown_pct": round(self.drawdown_pct, 4),
            "error_distribution": self.error_distribution,
            "calibration": {
                "brier": self.calibration.brier,
                "n": self.calibration.n,
                "unlocked": self.calibration.is_unlocked,
            }
            if self.calibration
            else None,
            "attribution": {
                "market_share": round(self.attribution.market_share, 4),
                "alpha_share": round(self.attribution.alpha_share, 4),
            }
            if self.attribution
            else None,
            "parameter_change_allowed": self.parameter_change_allowed,
            "parameter_change_reason": self.parameter_change_reason,
            "hypotheses": (self.clusters.hypotheses() if self.clusters else [])
            + (self.counterfactuals.hypotheses() if self.counterfactuals else []),
        }


def period_bounds(reference: datetime | None = None, days: int = 7) -> tuple[datetime, datetime]:
    """Rapor donemi sinirlari."""
    end = ensure_utc(reference) if reference else now_utc()
    return end - timedelta(days=days), end


def filter_period(
    trades: list[TradeRecord], start: datetime, end: datetime
) -> list[TradeRecord]:
    """Donem icinde KAPANMIS islemler.

    Acilis degil KAPANIS tarihine gore: bir islem ancak kapandiginda
    yargilanabilir hale gelir.
    """
    out = []
    for t in trades:
        closed = t.closed_at
        if closed is None:
            continue
        closed = ensure_utc(closed)
        if start <= closed <= end:
            out.append(t)
    return out
