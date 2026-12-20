"""trend_breakout — Donchian kirilimi + ATR takip stop (Bolum 9.2/1).

Tez: 20 gunluk tepenin hacim teyidiyle kirilmasi, trend rejiminde
sürüklenmeye devam eder. Bu Ruki'nin "genislik" avantajina uygundur
(Bolum 2.1): mikrosaniye gerektirmez, 300 sembolde ayni anda taranir.

Kirilim seviyesi MEVCUT mumu haric tutarak hesaplanir (indicators.
donchian); aksi halde "bugunku tepe bugun kirildi" tanimi geregi hep
dogru olur ve backtest yalan soyler.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.config.schema import Regime
from src.core.types import Direction, MarketContext, Rationale, Signal
from src.strategies.base import Strategy, StrategyParams


@dataclass(frozen=True)
class TrendBreakoutParams(StrategyParams):
    donchian_period: int = 20
    atr_stop_multiple: float = 2.0
    trail_atr_multiple: float = 2.5
    min_relative_volume: float = 1.5
    min_adx: float = 25.0


class TrendBreakout(Strategy):
    name = "trend_breakout"

    def __init__(self, params: TrendBreakoutParams | None = None) -> None:
        super().__init__(params or TrendBreakoutParams())

    def max_confidence(self) -> float:
        """Bu stratejinin ulasabilecegi en yuksek guven skoru.

        Sinyal birlestirme, agirlik x bu deger < esik ise stratejinin
        yapisal olarak sessiz oldugunu tespit eder.
        """
        return 0.85

    def version(self) -> str:
        return "1.0.0"

    def active_regimes(self) -> set[Regime]:
        # Yatayda kirilimlarin cogu sahtedir; krizde hicbir kirilim guvenilmez.
        return {Regime.TREND, Regime.HIGH_VOL}

    def evaluate(self, ctx: MarketContext) -> Signal | None:
        p: TrendBreakoutParams = self.params  # type: ignore[assignment]

        if not self.is_active_in(ctx.regime):
            return None
        if not ctx.has("dc_upper", "dc_lower", "atr_14", "adx", "rel_volume", "prev_close"):
            return None

        adx = ctx.feature("adx")
        if adx is None or adx < p.min_adx:
            return None

        rel_vol = ctx.feature("rel_volume")
        if rel_vol is None or rel_vol < p.min_relative_volume:
            # Hacimsiz kirilim = likidite yok = sahte kirilim.
            return None

        prev_close = ctx.feature("prev_close")
        upper = ctx.feature("dc_upper")
        lower = ctx.feature("dc_lower")
        atr = ctx.feature("atr_14")
        entry = ctx.reference_price or prev_close
        if None in (prev_close, upper, lower, atr) or atr <= 0 or entry <= 0:
            return None

        plus_di, minus_di = ctx.feature("plus_di"), ctx.feature("minus_di")

        if prev_close > upper and (plus_di is None or plus_di > (minus_di or 0)):
            direction = Direction.LONG
            level = upper
        elif prev_close < lower and (minus_di is None or minus_di > (plus_di or 0)):
            direction = Direction.SHORT
            level = lower
        else:
            return None

        sign = direction.sign
        stop = entry - sign * p.atr_stop_multiple * atr

        # HEDEF DEGIL, TAKIP STOP (Bolum 9.2/1: "ATR takip stop").
        #
        # Sabit hedef, trend takibinin calisma mekanizmasini kirar:
        # trend takibi kazananlarin kucuk bir kisminin COK buyumesiyle
        # para kazanir (sisman kuyruk). 3xATR'de kesilen bir kazanan,
        # 30xATR'lik bir trendi kaciran kazanandir.
        #
        # `target` yine de bracket emri icin gerekli (Bolum 11.6: stopsuz
        # veya korumasiz pozisyon yok), ama KASITLI olarak cok uzaga
        # konur — pratikte cikisi takip stop yapar.
        # Short tarafta fiyat sifirin altina inemez; hedefi girisin %5'ine
        # kirpiyoruz (pratikte ulasilmaz, cikisi yine takip stop yapar).
        target = entry + sign * 20.0 * atr
        if direction is Direction.SHORT:
            target = max(target, entry * 0.05)
        if (direction is Direction.LONG and stop >= entry) or (
            direction is Direction.SHORT and stop <= entry
        ):
            return None

        # Guven: ADX ve hacim ne kadar guclüyse o kadar yuksek, ama 0.85'i
        # asmaz. Bolum 12.1: maksimum guven = maksimum tehlike.
        adx_component = min(1.0, (adx - p.min_adx) / 25.0)
        vol_component = min(1.0, (rel_vol - p.min_relative_volume) / 2.0)
        confidence = round(min(0.85, 0.45 + 0.25 * adx_component + 0.15 * vol_component), 4)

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
                    f"ADX {adx:.1f} ile trend rejimi, {p.donchian_period} gunluk "
                    f"{'tepe' if direction is Direction.LONG else 'dip'} {level:.2f} kirildi, "
                    f"hacim 20g ortalamasinin {rel_vol:.1f} kati"
                ),
                neden_yanilmis_olurum=(
                    f"fiyat kirilim seviyesi {level:.2f} altina geri kapanirsa tez gecersiz; "
                    f"ayrica ADX {p.min_adx} altina duserse trend varsayimi coker. "
                    f"Cikis {p.trail_atr_multiple}xATR takip stopla yapilir — "
                    "kazanan serbest birakilir, kayip stop mesafesinde sabittir"
                ),
            ),
            ts=ctx.ts,
            regime=ctx.regime,
            trail_atr=p.trail_atr_multiple,
            features={"adx": adx, "rel_volume": rel_vol, "breakout_level": level, "atr": atr},
        )
