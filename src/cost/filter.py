"""Maliyet filtresi — altin kural (Bolum 13.2).

    if beklenen_deger < 3 x gidis_donus_maliyet:
        islem yapma

Bu TEK kural "saniyelik al-sat" fikrini kendiliginden eler; yuksek
frekansta maliyet edge'i her zaman yer. Elemesi iyidir.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.core.types import Direction, Signal
from src.cost.model import CostBreakdown, CostModel, expected_value


@dataclass(frozen=True)
class CostDecision:
    passed: bool
    expected_value_usd: float
    cost: CostBreakdown
    ratio: float
    required_ratio: float
    reason: str

    @property
    def cost_usd(self) -> float:
        return self.cost.total_usd

    def __str__(self) -> str:
        verdict = "GECTI" if self.passed else "REDDEDILDI"
        return (
            f"{verdict}: BD {self.expected_value_usd:.2f} $ / maliyet {self.cost_usd:.2f} $ "
            f"= {self.ratio:.2f}x (gereken {self.required_ratio:.1f}x)"
        )


class CostFilter:
    def __init__(self, model: CostModel, min_ratio: float) -> None:
        self.model = model
        self.min_ratio = min_ratio

    def evaluate(
        self,
        signal: Signal,
        size: float,
        win_probability: float | None = None,
        atr: float | None = None,
        spread_pct: float | None = None,
        expected_holding_days: float = 3.0,
        urgency: float = 1.0,
    ) -> CostDecision:
        """Sinyalin maliyet kapisindan gecip gecmedigi.

        Args:
            size: risk motorunun hesapladigi adet.
            win_probability: kazanma olasiligi. None ise sinyalin guven
                skoru kullanilir — ama kalibre olmayan guven iyimserdir,
                bu yuzden 0.6 ile kirpilir (Bolum 12.3a ruhu).
            expected_holding_days: swing ufkunda finansman ihmal edilemez.
        """
        notional = abs(size * signal.entry_price)
        if notional <= 0 or size <= 0:
            return CostDecision(
                False, 0.0, CostBreakdown(), 0.0, self.min_ratio, "pozisyon boyutu sifir"
            )

        # BEKLENEN DEGER — TEZIN CINSINE GORE.
        #
        # Fiyat hedefli tez: "hedefe mi once varir, stopa mi" -> p ile
        #   hedef/stop mesafelerinden hesaplanir.
        #
        # SURE BAZLI tez: cikis takvimle olur, hedefe carpmayla degil.
        # Orada `target_price` yalnizca bir referanstir ve beklenen
        # degeri ondan turetmek stratejinin HIC TASIMADIGI bir iddiayi
        # olcer. earnings_drift'te bu somut olarak sunu yapiyordu:
        #
        #   hedef +2.5 ATR / stop -3.0 ATR, p=0.485 -> BD -41.28 $
        #   (olculen tez ise 5 gunde CAR5 +%0.575, yani POZITIF)
        #
        # Sinyal olculen beklenen getirisini BEYAN ediyorsa o kullanilir.
        p = win_probability if win_probability is not None else min(0.6, signal.confidence)
        if signal.expected_return_pct is not None:
            ev = signal.expected_return_pct * notional
        else:
            ev = expected_value(signal.entry_price, signal.stop_price, signal.target_price, size, p)

        cost = self.model.round_trip(
            notional=notional,
            price=signal.entry_price,
            direction=signal.direction,
            atr=atr or signal.features.get("atr"),
            spread_pct=spread_pct,
            holding_days=expected_holding_days,
            urgency=urgency,
        )
        total = cost.total_usd

        if ev <= 0:
            return CostDecision(False, ev, cost, 0.0, self.min_ratio, "beklenen deger pozitif degil")
        if total <= 0:
            # Sifir maliyet gercekci degil; model bozuksa gecirmek yerine reddet.
            return CostDecision(False, ev, cost, 0.0, self.min_ratio, "maliyet modeli sifir dondu (supheli)")

        ratio = ev / total
        passed = ratio >= self.min_ratio
        reason = (
            "edge maliyetin yeterli kati"
            if passed
            else f"edge maliyetin sadece {ratio:.2f} kati, {self.min_ratio:.1f} gerekiyor"
        )
        return CostDecision(passed, ev, cost, round(ratio, 4), self.min_ratio, reason)
