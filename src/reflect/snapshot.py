"""Zengin anlik goruntu (Bolum 17.2).

  "Her islem aninda 60-80 ozellik dondurulur. Bu snapshot olmadan uc ay
   sonra 'neden kaybettik' sorusunun cevabi yoktur."

Snapshot bir DONDURMADIR: o andaki dunya hali, sonradan yeniden
hesaplanamaz bicimde saklanir. Gostergeleri sonradan yeniden hesaplamak,
duzeltilmis veriyle (split, temettu, revizyon) calismak demektir ve
gercek karar anini gizler.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import pandas as pd

from src.core.types import MarketContext, Signal
from src.risk.engine import RiskDecision
from src.risk.limits import PortfolioState
from src.utils.timeutils import ensure_utc

# Dondurulacak ozellik alanlari — Bolum 17.2'nin "60-80 ozellik"i.
FEATURE_KEYS = [
    "ema_9", "ema_21", "ema_50", "ema_200",
    "rsi_14", "atr_14", "atr_pct", "atr_percentile",
    "bb_mid", "bb_upper", "bb_lower", "bb_width",
    "adx", "plus_di", "minus_di",
    "dc_upper", "dc_lower",
    "obv", "rel_volume", "vwap",
    "ret_1", "ret_5", "ret_20", "realized_vol_20",
    "prev_open", "prev_high", "prev_low", "prev_close", "prev_volume",
]


@dataclass(frozen=True)
class FeatureSnapshot:
    """Bir karar anindaki tam dunya hali."""

    ts: datetime
    ticker: str
    features: dict
    market: dict
    portfolio: dict
    news: dict
    execution: dict

    def as_dict(self) -> dict:
        return {
            "ts": self.ts.isoformat(),
            "ticker": self.ticker,
            "features": self.features,
            "market": self.market,
            "portfolio": self.portfolio,
            "news": self.news,
            "execution": self.execution,
        }

    @property
    def feature_count(self) -> int:
        return (
            len(self.features) + len(self.market) + len(self.portfolio)
            + len(self.news) + len(self.execution)
        )


def capture_snapshot(
    ctx: MarketContext,
    signal: Signal,
    decision: RiskDecision,
    state: PortfolioState,
    spread_pct: float | None = None,
    session_minutes_from_open: float | None = None,
    vix: float | None = None,
    index_return: float | None = None,
    sector: str | None = None,
) -> FeatureSnapshot:
    """Karar anindaki her seyi dondurur.

    Bolum 17.2'nin listesi: rejim, ATR yuzdeligi, spread, gunun saati,
    sektor, endeks yonu, VIX, haber var miydi, hangi stratejiler
    tetikledi, guven skoru, o anki drawdown, kullanilan kaldirac,
    strateji surumu.
    """
    features = {}
    for key in FEATURE_KEYS:
        value = ctx.feature(key)
        if value is not None:
            features[key] = round(float(value), 6)

    ts = ensure_utc(ctx.ts)
    market = {
        "regime": ctx.regime.value,
        "sector": sector or ctx.sector,
        "hour_utc": ts.hour,
        "minute_utc": ts.minute,
        "weekday": ts.weekday(),
        "session_minutes_from_open": (
            round(session_minutes_from_open, 1) if session_minutes_from_open is not None else None
        ),
        "spread_pct": round(spread_pct, 6) if spread_pct is not None else None,
        "vix": vix,
        "index_daily_return": index_return,
        "relative_strength": ctx.relative_strength,
        "beta": ctx.beta,
        "reference_price": ctx.reference_price,
    }

    portfolio = {
        "equity": round(state.equity, 2),
        "peak_equity": round(state.peak_equity, 2),
        "drawdown_pct": round(state.drawdown_pct, 6),
        "open_positions": state.open_count,
        "gross_leverage": round(state.gross_leverage, 4),
        "margin_used_pct": round(state.margin_used_pct, 4),
        "trades_this_week": state.trades_this_week,
        "realized_pnl_today": round(state.realized_pnl_today, 2),
        "realized_pnl_week": round(state.realized_pnl_week, 2),
    }

    news = {
        "score": ctx.news_score,
        "importance": ctx.news_importance,
        "headline": (ctx.news_headline or "")[:200] or None,
        "had_news": bool(ctx.news_importance > 0),
    }

    execution = {
        "strategy": signal.strategy,
        "strategy_version": signal.strategy_version,
        "confidence": signal.confidence,
        "entry": signal.entry_price,
        "stop": signal.stop_price,
        "target": signal.target_price,
        "reward_risk": round(signal.reward_risk, 4),
        "leverage_used": decision.leverage.leverage if decision.leverage else None,
        "calibration_locked": decision.leverage.calibration_locked if decision.leverage else None,
        "size": decision.size.size if decision.size else None,
        "margin_required": round(decision.size.margin_required_usd, 2) if decision.size else None,
    }

    return FeatureSnapshot(ts, ctx.ticker, features, market, portfolio, news, execution)


def snapshot_to_frame(snapshots: list[dict]) -> pd.DataFrame:
    """Snapshot listesini kumeleme/analiz icin duz bir tabloya cevirir."""
    rows = []
    for snap in snapshots:
        flat: dict = {}
        for group in ("features", "market", "portfolio", "news", "execution"):
            for k, v in (snap.get(group) or {}).items():
                flat[f"{group[:4]}_{k}"] = v
        flat["ticker"] = snap.get("ticker")
        flat["ts"] = snap.get("ts")
        rows.append(flat)
    return pd.DataFrame(rows)
