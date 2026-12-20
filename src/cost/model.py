"""Maliyet motoru (Bolum 13).

Bolum 3.3'un aritmetigi bu modulun varlik sebebi:

    500 $ nominal, %0.2 gidis-donus spread -> ~1 $
    20 $ riske karsi 1 $ = risk butcesinin %5'i
    Yilda 200 islem x 1 $ = 200 $ = hesabin %10'u

Yani yilda 200 islem yapan sistem, sadece BASABAS kalmak icin %10
kazanmak zorunda. Maliyet tahmin edilmez, hesaplanir.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from src.config.schema import CostConfig
from src.core.types import Direction

TRADING_DAYS_PER_YEAR = 252
CALENDAR_DAYS_PER_YEAR = 365


@dataclass(frozen=True)
class CostBreakdown:
    """Bolum 13.1'in yedi kalemi, ayri ayri gorunur.

    Ayri tutmanin sebebi Bolum 13.4: hangi kalemin modeli sasirdigini
    bilmeden geri besleme yapilamaz.
    """

    commission_usd: float = 0.0
    spread_usd: float = 0.0
    slippage_usd: float = 0.0
    financing_usd: float = 0.0
    borrow_usd: float = 0.0
    fx_usd: float = 0.0
    details: dict = field(default_factory=dict)

    @property
    def total_usd(self) -> float:
        return (
            self.commission_usd
            + self.spread_usd
            + self.slippage_usd
            + self.financing_usd
            + self.borrow_usd
            + self.fx_usd
        )

    def as_dict(self) -> dict:
        return {
            "commission": round(self.commission_usd, 4),
            "spread": round(self.spread_usd, 4),
            "slippage": round(self.slippage_usd, 4),
            "financing": round(self.financing_usd, 4),
            "borrow": round(self.borrow_usd, 4),
            "fx": round(self.fx_usd, 4),
            "total": round(self.total_usd, 4),
            **self.details,
        }

    def __str__(self) -> str:
        return (
            f"toplam {self.total_usd:.2f} $ "
            f"(spread {self.spread_usd:.2f}, slipaj {self.slippage_usd:.2f}, "
            f"finansman {self.financing_usd:.2f})"
        )


class CostModel:
    """Gidis-donus maliyet hesabi."""

    def __init__(self, cfg: CostConfig) -> None:
        self.cfg = cfg

    def spread_cost(self, notional: float, spread_pct: float | None = None) -> float:
        """Gidis-donus spread maliyeti.

        `spread_pct` TEK YONLUK spread yuzdesidir; gidis ve donus olmak
        uzere iki kere odenir. Capital.com'da komisyon yoktur, maliyet
        tamamen buraya gomuludur (Bolum 21.1).
        """
        s = self.cfg.default_spread_pct if spread_pct is None else spread_pct
        return abs(notional) * s * 2

    def slippage_cost(
        self,
        notional: float,
        price: float,
        atr: float | None = None,
        urgency: float = 1.0,
    ) -> float:
        """Tahmini slipaj (gidis + donus).

        ATR bazli model: volatil enstrumanda dolum daha kotu olur.
        Ucretsiz IEX verisiyle calisildigi icin (Bolum 7.3) tahmin
        muhafazakar tutulur — sonra `realized.py` bunu olcup duzeltir.
        """
        if self.cfg.slippage_model == "fixed":
            per_side = abs(notional) * 0.0005
        elif self.cfg.slippage_model == "spread_multiple":
            per_side = abs(notional) * self.cfg.default_spread_pct * 0.5
        else:  # atr_based
            if atr is None or price <= 0:
                per_side = abs(notional) * 0.0005
            else:
                # Bir ATR'nin %5'i kadar kayma varsayimi.
                atr_fraction = 0.05 * (atr / price)
                per_side = abs(notional) * atr_fraction
        return per_side * 2 * max(0.5, urgency)

    def financing_cost(self, notional: float, holding_days: float, direction: Direction) -> float:
        """CFD gecelik finansman (Bolum 13.1, 21.1).

        Nominal tutar uzerinden gunluk tahakkuk eder. Bu kalem, Kova A'nin
        (haftalarca tutulan kaldiracsiz portfoy) neden CFD ile mantikli
        olmadigini gosteren kalemdir — planda karara baglandi.
        """
        if holding_days <= 0:
            return 0.0
        daily = self.cfg.overnight_financing_annual / CALENDAR_DAYS_PER_YEAR
        return abs(notional) * daily * holding_days

    def borrow_cost(self, notional: float, holding_days: float, direction: Direction) -> float:
        """Aciga satista odunc ucreti. Long pozisyonda 0."""
        if direction is Direction.LONG or holding_days <= 0:
            return 0.0
        daily = self.cfg.borrow_fee_annual / CALENDAR_DAYS_PER_YEAR
        return abs(notional) * daily * holding_days

    def fx_cost(self, notional: float, convert: bool = False) -> float:
        """CHF <-> USD donusum (Bolum 13.3).

        VARSAYILAN 0: kural "bir kere donustur, USD bakiyesi tut". Her
        islemde donusturmek bu maliyeti her islemde odemek demektir ve
        2.000 $ sermayede edge'i tek basina yer.
        """
        return abs(notional) * self.cfg.fx_conversion_pct if convert else 0.0

    def round_trip(
        self,
        notional: float,
        price: float,
        direction: Direction,
        atr: float | None = None,
        spread_pct: float | None = None,
        holding_days: float = 0.0,
        urgency: float = 1.0,
        convert_fx: bool = False,
    ) -> CostBreakdown:
        """Bir islemin toplam gidis-donus maliyeti."""
        return CostBreakdown(
            commission_usd=0.0,  # Capital.com CFD'de komisyon yok, spread'e gomulu
            spread_usd=self.spread_cost(notional, spread_pct),
            slippage_usd=self.slippage_cost(notional, price, atr, urgency),
            financing_usd=self.financing_cost(notional, holding_days, direction),
            borrow_usd=self.borrow_cost(notional, holding_days, direction),
            fx_usd=self.fx_cost(notional, convert_fx),
            details={
                "notional": round(notional, 2),
                "holding_days": holding_days,
                "spread_pct_used": spread_pct if spread_pct is not None else self.cfg.default_spread_pct,
            },
        )


def expected_value(
    entry: float,
    stop: float,
    target: float,
    size: float,
    win_probability: float,
) -> float:
    """Beklenen deger (dolar).

        BD = p x kazanc - (1-p) x kayip

    Bolum 2.3 anti-hedefi hatirlatmasi: hedef POZITIF BEKLENEN DEGERDIR,
    isabet orani degil. Iyi sistemler %45-58 isabetle calisir.
    """
    if not 0.0 <= win_probability <= 1.0:
        raise ValueError("win_probability 0..1 araliginda olmali")
    win = abs(target - entry) * size
    loss = abs(entry - stop) * size
    return win_probability * win - (1 - win_probability) * loss
