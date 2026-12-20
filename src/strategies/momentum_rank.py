"""momentum_rank — en guclu N sembol, haftalik rebalance (Bolum 9.2/3).

Tez: goreli guc surer (cross-sectional momentum). Akademik olarak en iyi
belgelenmis anomalilerden biri.

Bu strateji digerlerinden farkli: karari TEK sembole bakarak veremez,
evrenin tamamina gore siralamayi bilmesi gerekir. Siralama `ctx.extras`
icinden okunur — orkestrator tarama asamasinda doldurur. Siralama yoksa
strateji sinyal URETMEZ (tahmin etmez).
"""

from __future__ import annotations

from dataclasses import dataclass

from src.config.schema import Regime
from src.core.types import Direction, MarketContext, Rationale, Signal
from src.strategies.base import Strategy, StrategyParams


@dataclass(frozen=True)
class MomentumRankParams(StrategyParams):
    top_n: int = 5
    lookback: str = "ret_20"
    atr_stop_multiple: float = 2.0
    target_atr_multiple: float = 4.0
    min_relative_strength: float = 0.0


class MomentumRank(Strategy):
    name = "momentum_rank"

    def __init__(self, params: MomentumRankParams | None = None) -> None:
        super().__init__(params or MomentumRankParams())

    def max_confidence(self) -> float:
        """Bu stratejinin ulasabilecegi en yuksek guven skoru.

        Sinyal birlestirme, agirlik x bu deger < esik ise stratejinin
        yapisal olarak sessiz oldugunu tespit eder.
        """
        return 0.80

    def version(self) -> str:
        return "1.0.0"

    def active_regimes(self) -> set[Regime]:
        return {Regime.TREND}

    def evaluate(self, ctx: MarketContext) -> Signal | None:
        p: MomentumRankParams = self.params  # type: ignore[assignment]

        if not self.is_active_in(ctx.regime):
            return None

        rank = ctx.extras.get("momentum_rank")
        universe_size = ctx.extras.get("momentum_universe_size")
        if rank is None or universe_size is None:
            # Siralama bilinmiyor: "karar veremiyorum" (Bolum 10.1).
            return None
        if rank > p.top_n:
            return None

        if ctx.relative_strength is not None and ctx.relative_strength < p.min_relative_strength:
            # Endeksin gerisindeyse "guclu" degildir; mutlak getiri yanilticidir.
            return None

        if not ctx.has("atr_14", "prev_close", p.lookback):
            return None
        atr = ctx.feature("atr_14")
        prev_close = ctx.feature("prev_close")
        momentum = ctx.feature(p.lookback)
        entry = ctx.reference_price or prev_close
        if None in (atr, prev_close, momentum) or atr <= 0 or entry <= 0 or momentum <= 0:
            return None

        stop = entry - p.atr_stop_multiple * atr
        target = entry + p.target_atr_multiple * atr
        if stop >= entry:
            return None

        rank_component = (p.top_n - rank + 1) / p.top_n
        confidence = round(min(0.80, 0.40 + 0.35 * rank_component), 4)

        return Signal(
            ticker=ctx.ticker,
            direction=Direction.LONG,
            entry_price=entry,
            stop_price=stop,
            target_price=target,
            confidence=confidence,
            strategy=self.name,
            strategy_version=self.version(),
            rationale=Rationale(
                neden_calismali=(
                    f"{universe_size} sembollük evrende momentum sirasi {rank}/{p.top_n}, "
                    f"{p.lookback} getirisi {momentum:.2%}"
                    + (f", endekse goreli guc {ctx.relative_strength:+.2%}" if ctx.relative_strength is not None else "")
                ),
                neden_yanilmis_olurum=(
                    "momentum siralamasindan dusmesi veya rejimin trendden cikmasi tezi "
                    "gecersiz kilar; momentum donuslerde en sert cezayi alan faktordur"
                ),
            ),
            ts=ctx.ts,
            regime=ctx.regime,
            features={"rank": rank, "momentum": momentum, "atr": atr},
        )
