"""Backtest metrikleri (Bolum 15.5).

Oncelik sirasi KASITLI: maksimum drawdown -> profit factor -> getiri.

Getiriye once bakmak, 2.000 $ hesapta en yaygin hatadir: %40 getiri
getiren ama yolda %35 drawdown yasayan bir sistem, gercek parayla
yasanamaz — insan once panikler, sonra kapatir.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np

TRADING_DAYS = 252


@dataclass(frozen=True)
class TradeRecord:
    """Metrik hesabi icin kapanmis islem."""

    ticker: str
    strategy: str
    regime: str
    direction: str
    pnl_usd: float
    entry_price: float
    exit_price: float
    size: float
    holding_days: float
    cost_usd: float
    spread_usd: float
    exit_reason: str
    confidence: float = 0.0
    opened_at: datetime | None = None
    closed_at: datetime | None = None

    @property
    def is_win(self) -> bool:
        return self.pnl_usd > 0


@dataclass
class BacktestMetrics:
    """Bolum 15.5'in tam listesi."""

    total_return_pct: float
    cagr: float
    max_drawdown_pct: float
    sharpe: float
    sortino: float
    profit_factor: float
    win_rate: float
    avg_win_loss_ratio: float
    longest_losing_streak: int
    trade_count: int
    total_spread_paid: float
    total_cost_paid: float
    final_equity: float
    initial_equity: float
    by_strategy_regime: dict = field(default_factory=dict)
    exposure_pct: float = 0.0

    def passes_phase3_gate(self) -> tuple[bool, list[str]]:
        """Faz 3 kapisi (Bolum 22): PF > 1.3, maks DD < %8, >= 100 islem."""
        failures = []
        if self.trade_count < 100:
            failures.append(f"islem sayisi {self.trade_count} < 100")
        if self.profit_factor <= 1.3:
            failures.append(f"profit factor {self.profit_factor:.2f} <= 1.3")
        if self.max_drawdown_pct >= 0.08:
            failures.append(f"maks drawdown {self.max_drawdown_pct:.2%} >= %8")
        return (not failures, failures)

    def passes_phase1_gate(self) -> tuple[bool, list[str]]:
        """Faz 1 kapisi (Bolum 22): walk-forward'da profit factor > 1.2."""
        if self.profit_factor > 1.2:
            return True, []
        return False, [f"profit factor {self.profit_factor:.2f} <= 1.2"]

    def report(self) -> str:
        lines = [
            "═" * 62,
            "BACKTEST SONUCU  (oncelik: maks DD -> profit factor -> getiri)",
            "═" * 62,
            f"  Maksimum drawdown : {self.max_drawdown_pct:>8.2%}",
            f"  Profit factor     : {self.profit_factor:>8.2f}",
            f"  Toplam getiri     : {self.total_return_pct:>8.2%}",
            f"  CAGR              : {self.cagr:>8.2%}",
            "  " + "─" * 58,
            f"  Sharpe            : {self.sharpe:>8.2f}",
            f"  Sortino           : {self.sortino:>8.2f}",
            f"  Kazanma orani     : {self.win_rate:>8.2%}",
            f"  Ort. kazanc/kayip : {self.avg_win_loss_ratio:>8.2f}",
            f"  En uzun kayip seri: {self.longest_losing_streak:>8d}",
            f"  Islem sayisi      : {self.trade_count:>8d}",
            "  " + "─" * 58,
            f"  Odenen spread     : {self.total_spread_paid:>8.2f} $"
            + (f"  (getirinin %{abs(self.total_spread_paid / (self.final_equity - self.initial_equity) * 100):.0f}'i)"
               if abs(self.final_equity - self.initial_equity) > 1e-6 else ""),
            f"  Toplam maliyet    : {self.total_cost_paid:>8.2f} $",
            f"  Ozkaynak          : {self.initial_equity:.2f} $ -> {self.final_equity:.2f} $",
        ]
        if self.by_strategy_regime:
            lines += ["  " + "─" * 58, "  STRATEJI x REJIM (profit factor) — Bolum 17.8"]
            regimes = sorted({r for v in self.by_strategy_regime.values() for r in v})
            lines.append("    " + " " * 18 + "".join(f"{r:>11s}" for r in regimes))
            for strat, cells in sorted(self.by_strategy_regime.items()):
                row = "".join(
                    f"{cells[r]['profit_factor']:>11.2f}" if r in cells else f"{'-':>11s}"
                    for r in regimes
                )
                lines.append(f"    {strat:<18s}{row}")
        lines.append("═" * 62)
        return "\n".join(lines)


def max_drawdown(equity_curve: list[float]) -> float:
    """Tepeden en buyuk dusus (pozitif oran)."""
    if len(equity_curve) < 2:
        return 0.0
    arr = np.asarray(equity_curve, dtype=float)
    peaks = np.maximum.accumulate(arr)
    dd = (peaks - arr) / np.where(peaks > 0, peaks, 1.0)
    return float(dd.max())


def profit_factor(trades: list[TradeRecord]) -> float:
    """Brut kazanc / brut kayip.

    Kayipsiz seride sonsuz yerine buyuk sonlu deger doner; sonsuz bir
    metrik siralamalarda ve esik karsilastirmalarinda patlar.
    """
    gross_win = sum(t.pnl_usd for t in trades if t.pnl_usd > 0)
    gross_loss = -sum(t.pnl_usd for t in trades if t.pnl_usd < 0)
    if gross_loss <= 0:
        return 999.0 if gross_win > 0 else 0.0
    return gross_win / gross_loss


def sharpe_ratio(returns: list[float], periods_per_year: int = TRADING_DAYS) -> float:
    if len(returns) < 2:
        return 0.0
    arr = np.asarray(returns, dtype=float)
    sd = arr.std(ddof=1)
    if sd == 0:
        return 0.0
    return float(arr.mean() / sd * math.sqrt(periods_per_year))


def sortino_ratio(returns: list[float], periods_per_year: int = TRADING_DAYS) -> float:
    """Sadece asagi yonlu volatiliteyi cezalandirir."""
    if len(returns) < 2:
        return 0.0
    arr = np.asarray(returns, dtype=float)
    downside = arr[arr < 0]
    if len(downside) == 0:
        return float(arr.mean() / 1e-9 * math.sqrt(periods_per_year)) if arr.mean() > 0 else 0.0
    dd = downside.std(ddof=1) if len(downside) > 1 else abs(downside[0])
    if dd == 0:
        return 0.0
    return float(arr.mean() / dd * math.sqrt(periods_per_year))


def longest_losing_streak(trades: list[TradeRecord]) -> int:
    """En uzun ardisik kayip serisi.

    Bolum 17.3 E kategorisiyle birlikte okunmali: pozitif beklenen
    degerli bir sistemde 6-8 ardisik kayip normaldir. Bu sayiyi bilmek,
    yasandiginda sistemi kapatmamak icin gerekir.
    """
    longest = current = 0
    for t in trades:
        if t.pnl_usd < 0:
            current += 1
            longest = max(longest, current)
        else:
            current = 0
    return longest


def strategy_regime_matrix(trades: list[TradeRecord]) -> dict:
    """Bolum 17.8: "sistemin en degerli tek tablosu"."""
    buckets: dict[str, dict[str, list[TradeRecord]]] = {}
    for t in trades:
        buckets.setdefault(t.strategy, {}).setdefault(t.regime, []).append(t)
    return {
        strat: {
            regime: {
                "profit_factor": round(profit_factor(rows), 3),
                "trades": len(rows),
                "pnl": round(sum(r.pnl_usd for r in rows), 2),
                "win_rate": round(sum(1 for r in rows if r.is_win) / len(rows), 3),
            }
            for regime, rows in regimes.items()
        }
        for strat, regimes in buckets.items()
    }


def compute_metrics(
    trades: list[TradeRecord],
    equity_curve: list[float],
    initial_equity: float,
    days: float,
    daily_returns: list[float] | None = None,
) -> BacktestMetrics:
    final_equity = equity_curve[-1] if equity_curve else initial_equity
    total_return = (final_equity / initial_equity - 1) if initial_equity > 0 else 0.0

    years = max(days / 365.25, 1e-9)
    cagr = ((final_equity / initial_equity) ** (1 / years) - 1) if initial_equity > 0 and final_equity > 0 else -1.0

    if daily_returns is None:
        arr = np.asarray(equity_curve, dtype=float)
        daily_returns = list(np.diff(arr) / arr[:-1]) if len(arr) > 1 else []

    wins = [t.pnl_usd for t in trades if t.pnl_usd > 0]
    losses = [-t.pnl_usd for t in trades if t.pnl_usd < 0]
    avg_win = float(np.mean(wins)) if wins else 0.0
    avg_loss = float(np.mean(losses)) if losses else 0.0

    return BacktestMetrics(
        total_return_pct=total_return,
        cagr=cagr,
        max_drawdown_pct=max_drawdown(equity_curve),
        sharpe=sharpe_ratio(daily_returns),
        sortino=sortino_ratio(daily_returns),
        profit_factor=profit_factor(trades),
        win_rate=(len(wins) / len(trades)) if trades else 0.0,
        avg_win_loss_ratio=(avg_win / avg_loss) if avg_loss > 0 else 0.0,
        longest_losing_streak=longest_losing_streak(trades),
        trade_count=len(trades),
        total_spread_paid=sum(t.spread_usd for t in trades),
        total_cost_paid=sum(t.cost_usd for t in trades),
        final_equity=final_equity,
        initial_equity=initial_equity,
        by_strategy_regime=strategy_regime_matrix(trades),
    )
