"""mean_reversion — BB alt bandi + RSI<30 + yatay rejim (Bolum 9.2/2).

Tez: yatay rejimde asiri satim, ortalamaya donusle sonuclanir.

En tehlikeli strateji: dusen bicagi yakalar. Bu yuzden iki koruma var:
  1. YALNIZCA yatay rejimde calisir — trendde ortalamaya donus, trende
     karsi islem demektir ve trend ortalamayi kendisi tasir.
  2. Stop siki (Bolum 9.2: "siki stop") ve hedef ortalamaya kadar, oteye degil.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.config.schema import Regime
from src.core.types import Direction, MarketContext, Rationale, Signal
from src.strategies.base import Strategy, StrategyParams


@dataclass(frozen=True)
class MeanReversionParams(StrategyParams):
    rsi_oversold: float = 30.0
    rsi_overbought: float = 70.0
    atr_stop_multiple: float = 1.25
    max_adx: float = 20.0
    min_bb_width: float = 0.02


class MeanReversion(Strategy):
    name = "mean_reversion"

    def __init__(self, params: MeanReversionParams | None = None) -> None:
        super().__init__(params or MeanReversionParams())

    def max_confidence(self) -> float:
        """Bu stratejinin ulasabilecegi en yuksek guven skoru.

        Sinyal birlestirme, agirlik x bu deger < esik ise stratejinin
        yapisal olarak sessiz oldugunu tespit eder.
        """
        return 0.80

    def version(self) -> str:
        return "1.0.0"

    def active_regimes(self) -> set[Regime]:
        # SADECE yatay. Bu kisit stratejinin can simididir.
        return {Regime.RANGE}

    def evaluate(self, ctx: MarketContext) -> Signal | None:
        p: MeanReversionParams = self.params  # type: ignore[assignment]

        if not self.is_active_in(ctx.regime):
            return None
        if not ctx.has("rsi_14", "bb_lower", "bb_upper", "bb_mid", "atr_14", "prev_close", "adx"):
            return None

        adx = ctx.feature("adx")
        if adx is None or adx > p.max_adx:
            return None

        bb_width = ctx.feature("bb_width")
        if bb_width is None or bb_width < p.min_bb_width:
            # Bant cok darsa hareket yok; spread edge'i yer (Bolum 3.3).
            return None

        rsi = ctx.feature("rsi_14")
        prev_close = ctx.feature("prev_close")
        lower, upper, mid = ctx.feature("bb_lower"), ctx.feature("bb_upper"), ctx.feature("bb_mid")
        atr = ctx.feature("atr_14")
        entry = ctx.reference_price or prev_close
        if None in (rsi, prev_close, lower, upper, mid, atr) or atr <= 0 or entry <= 0:
            return None

        if rsi < p.rsi_oversold and prev_close <= lower:
            direction, band = Direction.LONG, lower
        elif rsi > p.rsi_overbought and prev_close >= upper:
            direction, band = Direction.SHORT, upper
        else:
            return None

        sign = direction.sign
        stop = entry - sign * p.atr_stop_multiple * atr
        target = mid  # hedef ORTALAMA; otesini istemek tezi asar

        # Hedef girisin yanlis tarafindaysa firsat zaten kapanmis.
        if (direction is Direction.LONG and target <= entry) or (
            direction is Direction.SHORT and target >= entry
        ):
            return None
        if (direction is Direction.LONG and stop >= entry) or (
            direction is Direction.SHORT and stop <= entry
        ):
            return None

        extremity = abs(rsi - 50) / 50
        confidence = round(min(0.80, 0.40 + 0.35 * extremity), 4)

        return Signal(
            ticker=ctx.ticker,
            direction=direction,
            entry_price=entry,
            stop_price=stop,
            target_price=target,
            confidence=confidence,
            strategy=self.name,
            strategy_version=self.version(),
            rationale=Rationale(
                neden_calismali=(
                    f"yatay rejim (ADX {adx:.1f} < {p.max_adx}), RSI {rsi:.1f} asiri "
                    f"{'satim' if direction is Direction.LONG else 'alim'}, fiyat BB "
                    f"{'alt' if direction is Direction.LONG else 'ust'} bandinda ({band:.2f}); "
                    f"hedef bant ortasi {mid:.2f}"
                ),
                neden_yanilmis_olurum=(
                    f"ADX {p.max_adx} ustune cikip rejim trende donerse ortalamaya donus tezi "
                    "coker ve pozisyon trendin karsisinda kalir; fiyat banttan uzaklasmaya "
                    "devam ederse stop tetiklenir"
                ),
            ),
            ts=ctx.ts,
            regime=ctx.regime,
            features={"rsi": rsi, "adx": adx, "bb_band": band, "bb_mid": mid, "atr": atr},
        )
