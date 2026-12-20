"""news_reaction — ikinci dalga stratejisi (Bolum 2.1, 9.2/4).

Bu strateji Ruki'nin merkezi tezini tasir: HIZ YARISI KAYBEDILMISTIR.
Ko-lokasyondaki HFT firmalari haberin ilk saniyelerini alir. Ruki
haberin ILK dalgasina degil, sonrasindaki 5-60 dakikalik SURUKLENMEYE
oynar (post-earnings announcement drift literaturu).

Bu yuzden UC KOSUL birlikte aranir ve hicbiri tek basina yetmez:
  1. haber skoru (yon + onem)
  2. hacim patlamasi (kurumsal ilgi teyidi)
  3. FIYAT TEYIDI (haber yonuyle ayni yonde hareket)

Ucuncu kosul kritik: haber "iyi" ama fiyat dusuyorsa piyasa o haberi
zaten fiyatlamis ya da baska bir sey biliyordur.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.config.schema import Regime
from src.core.types import Direction, MarketContext, Rationale, Signal
from src.strategies.base import Strategy, StrategyParams


@dataclass(frozen=True)
class NewsReactionParams(StrategyParams):
    min_importance: float = 0.6
    min_abs_direction: float = 0.4
    min_relative_volume: float = 2.0
    atr_stop_multiple: float = 2.0
    target_atr_multiple: float = 3.0


class NewsReaction(Strategy):
    name = "news_reaction"

    def __init__(self, params: NewsReactionParams | None = None) -> None:
        super().__init__(params or NewsReactionParams())

    def max_confidence(self) -> float:
        """Bu stratejinin ulasabilecegi en yuksek guven skoru.

        Sinyal birlestirme, agirlik x bu deger < esik ise stratejinin
        yapisal olarak sessiz oldugunu tespit eder.
        """
        return 0.75

    def version(self) -> str:
        return "1.0.0"

    def active_regimes(self) -> set[Regime]:
        # Krizde haber tepkisi guvenilmez: her sey ayni yone gider.
        return {Regime.TREND, Regime.RANGE, Regime.HIGH_VOL}

    def evaluate(self, ctx: MarketContext) -> Signal | None:
        p: NewsReactionParams = self.params  # type: ignore[assignment]

        if not self.is_active_in(ctx.regime):
            return None
        if ctx.news_importance < p.min_importance:
            return None
        if abs(ctx.news_score) < p.min_abs_direction:
            return None
        if not ctx.has("atr_14", "prev_close", "rel_volume", "ret_1"):
            return None

        rel_vol = ctx.feature("rel_volume")
        if rel_vol is None or rel_vol < p.min_relative_volume:
            return None

        atr = ctx.feature("atr_14")
        prev_close = ctx.feature("prev_close")
        last_return = ctx.feature("ret_1")
        entry = ctx.reference_price or prev_close
        if None in (atr, prev_close, last_return) or atr <= 0 or entry <= 0:
            return None

        direction = Direction.LONG if ctx.news_score > 0 else Direction.SHORT

        # 3. kosul: fiyat teyidi. Haber yonu ile fiyat yonu ayrismissa cik.
        if direction is Direction.LONG and last_return <= 0:
            return None
        if direction is Direction.SHORT and last_return >= 0:
            return None

        sign = direction.sign
        stop = entry - sign * p.atr_stop_multiple * atr
        target = entry + sign * p.target_atr_multiple * atr
        if (direction is Direction.LONG and stop >= entry) or (
            direction is Direction.SHORT and stop <= entry
        ):
            return None

        confidence = round(
            min(0.75, 0.35 + 0.25 * ctx.news_importance + 0.15 * min(1.0, (rel_vol - p.min_relative_volume) / 3.0)),
            4,
        )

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
                    f"haber onemi {ctx.news_importance:.2f}, yon {ctx.news_score:+.2f}"
                    + (f' ("{ctx.news_headline[:60]}")' if ctx.news_headline else "")
                    + f"; hacim ortalamanin {rel_vol:.1f} kati; fiyat teyidi var "
                    f"(son mum {last_return:+.2%}). Ilk dalga degil, 5-60 dk surukleme hedefleniyor."
                ),
                neden_yanilmis_olurum=(
                    "fiyat haber yonunun tersine donerse piyasa haberi zaten fiyatlamis demektir; "
                    "haber sonrasi ilk sok geri alinirsa (fade) tez gecersiz"
                ),
            ),
            ts=ctx.ts,
            regime=ctx.regime,
            features={
                "news_score": ctx.news_score,
                "news_importance": ctx.news_importance,
                "rel_volume": rel_vol,
                "atr": atr,
            },
        )
