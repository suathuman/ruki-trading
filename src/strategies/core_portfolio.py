"""core_portfolio — Kova A, kaldiracsiz (Bolum 9.2/5).

DURUM: Faz 4'te KAPALI (config'te enabled: false, sleeve_a_pct: 0.0).

Gerekce (planda acik nokta 3 olarak karara baglandi): Bolum 11.6 yalnizca
CFD ile islem yapilmasini sart kosuyor, cunku Capital.com'da gercek hisse
islemlerinde stop loss / take profit ayarlanamiyor. Ama CFD'de haftalarca
pozisyon tutmak her gun gecelik finansman odemek demek — kaldiracsiz bir
portfoy kovasinda bu saf maliyettir, karsiliginda hicbir sey alinmaz.

Kod korunuyor cunku ileride Kova A ayri bir Alpaca hesabinda (komisyonsuz
GERCEK hisse, finansman yok) acilabilir. O gun geldiginde strateji hazir.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.config.schema import Regime
from src.core.types import Direction, MarketContext, Rationale, Signal
from src.strategies.base import Strategy, StrategyParams


@dataclass(frozen=True)
class CorePortfolioParams(StrategyParams):
    trend_ema: str = "ema_200"
    min_above_pct: float = 0.0
    stop_atr_multiple: float = 4.0
    target_atr_multiple: float = 12.0
    min_ret_20: float = 0.0


class CorePortfolio(Strategy):
    name = "core_portfolio"

    def __init__(self, params: CorePortfolioParams | None = None) -> None:
        super().__init__(params or CorePortfolioParams())

    def max_confidence(self) -> float:
        """Bu stratejinin ulasabilecegi en yuksek guven skoru.

        Sinyal birlestirme, agirlik x bu deger < esik ise stratejinin
        yapisal olarak sessiz oldugunu tespit eder.
        """
        return 0.70

    def version(self) -> str:
        return "1.0.0"

    def active_regimes(self) -> set[Regime]:
        return {Regime.TREND, Regime.RANGE}

    def evaluate(self, ctx: MarketContext) -> Signal | None:
        p: CorePortfolioParams = self.params  # type: ignore[assignment]

        if not self.is_active_in(ctx.regime):
            return None
        if not ctx.has(p.trend_ema, "prev_close", "atr_14", "ret_20"):
            return None

        ema200 = ctx.feature(p.trend_ema)
        prev_close = ctx.feature("prev_close")
        atr = ctx.feature("atr_14")
        ret20 = ctx.feature("ret_20")
        entry = ctx.reference_price or prev_close
        if None in (ema200, prev_close, atr, ret20) or atr <= 0 or entry <= 0 or ema200 <= 0:
            return None

        above = (prev_close - ema200) / ema200
        if above < p.min_above_pct or ret20 < p.min_ret_20:
            return None

        stop = entry - p.stop_atr_multiple * atr
        target = entry + p.target_atr_multiple * atr
        if stop >= entry:
            return None

        return Signal(
            ticker=ctx.ticker,
            direction=Direction.LONG,
            entry_price=entry,
            stop_price=stop,
            target_price=target,
            confidence=round(min(0.70, 0.45 + min(0.25, above)), 4),
            strategy=self.name,
            strategy_version=self.version(),
            rationale=Rationale(
                neden_calismali=(
                    f"fiyat 200 EMA'nin %{above * 100:.1f} ustunde, 20 gunluk getiri "
                    f"{ret20:+.2%}; uzun ufuklu kalite/trend filtresi"
                ),
                neden_yanilmis_olurum=(
                    "fiyat 200 EMA altina kapanirsa uzun vadeli trend tezi gecersiz olur"
                ),
            ),
            ts=ctx.ts,
            regime=ctx.regime,
            features={"above_ema200_pct": above, "ret_20": ret20, "atr": atr},
        )
