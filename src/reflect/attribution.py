"""Alfa ayristirma (Bolum 17.4) — kar tarafinda daha da supheci.

  "Kazanclarda soru 'neden kazandik' degil, 'KAZANCIN NE KADARI GERCEKTEN
   BIZIM?'

       islem_getirisi = piyasa_betasi + sektor_hareketi + strateji_alfasi + gurultu

   Boga piyasasinda her strateji dahi gorunur. Alfa ayristirilmazsa Ruki,
   piyasanin yukselmesini kendi zekasi sanir ve dususte bunu aci sekilde
   ogrenir."
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Attribution:
    """Bir islemin getirisinin bilesenlere ayrilmasi."""

    total_return: float
    market_component: float
    sector_component: float
    alpha: float
    beta: float
    holding_days: float

    @property
    def alpha_share(self) -> float:
        """Getirinin gercekten stratejiye ait olan orani."""
        if abs(self.total_return) < 1e-12:
            return 0.0
        return self.alpha / self.total_return

    def __str__(self) -> str:
        return (
            f"getiri {self.total_return:+.2%} = piyasa {self.market_component:+.2%} "
            f"+ sektor {self.sector_component:+.2%} + alfa {self.alpha:+.2%} "
            f"(beta {self.beta:.2f})"
        )


def attribute_trade(
    trade_return: float,
    market_return: float,
    beta: float,
    sector_return: float | None = None,
    holding_days: float = 0.0,
) -> Attribution:
    """Tek bir islemin getiri ayristirmasi.

    Args:
        trade_return: islemin yuzde getirisi (0.05 = %5).
        market_return: ayni donemde endeksin getirisi.
        beta: sembolun piyasa betasi.
        sector_return: sektor ETF'inin getirisi; None ise sektor bileseni 0.

    Model:
        piyasa   = beta x endeks_getirisi
        sektor   = (sektor_getirisi - beta x endeks_getirisi), sektorun
                   endeksten AYRISAN kismi (cifte sayim olmasin diye)
        alfa     = kalan
    """
    market_component = beta * market_return
    if sector_return is None:
        sector_component = 0.0
    else:
        sector_component = sector_return - market_component
    alpha = trade_return - market_component - sector_component
    return Attribution(
        total_return=trade_return,
        market_component=market_component,
        sector_component=sector_component,
        alpha=alpha,
        beta=beta,
        holding_days=holding_days,
    )


@dataclass(frozen=True)
class PortfolioAttribution:
    n_trades: int
    total_return: float
    market_share: float
    sector_share: float
    alpha_share: float
    mean_beta: float

    @property
    def is_alpha_driven(self) -> bool:
        """Getirinin cogunlugu stratejiden mi geliyor?"""
        return self.alpha_share > 0.5

    def verdict(self) -> str:
        if self.n_trades < 20:
            return f"ornek yetersiz (n={self.n_trades}) — ayristirma guvenilir degil"
        if self.alpha_share > 0.6:
            return "getirinin cogunlugu strateji alfasindan"
        if self.alpha_share > 0.3:
            return "getiri karma: strateji ve piyasa birlikte"
        if self.total_return > 0:
            return (
                "UYARI: getirinin cogunlugu PIYASA BETASINDAN. Boga piyasasinda "
                "her strateji dahi gorunur; dususte bu getiri geri gider."
            )
        return "getiri negatif; alfa ayristirmasi tanisal amacli"

    def render(self) -> str:
        return (
            f"Alfa ayristirma (n={self.n_trades}): getirinin "
            f"%{self.market_share * 100:.0f}'i piyasa betasi, "
            f"%{self.sector_share * 100:.0f}'i sektor, "
            f"%{self.alpha_share * 100:.0f}'i strateji alfasi\n"
            f"  -> {self.verdict()}"
        )


def attribute_portfolio(attributions: list[Attribution]) -> PortfolioAttribution:
    """Islem kumesinin toplu ayristirmasi.

    Paylar MUTLAK deger uzerinden hesaplanir: birbirini goturen pozitif
    ve negatif bilesenler "hicbir sey olmadi" gibi gorunmesin.
    """
    if not attributions:
        return PortfolioAttribution(0, 0.0, 0.0, 0.0, 0.0, 0.0)

    total = sum(a.total_return for a in attributions)
    market = sum(a.market_component for a in attributions)
    sector = sum(a.sector_component for a in attributions)
    alpha = sum(a.alpha for a in attributions)

    magnitude = abs(market) + abs(sector) + abs(alpha)
    if magnitude < 1e-12:
        shares = (0.0, 0.0, 0.0)
    else:
        shares = (abs(market) / magnitude, abs(sector) / magnitude, abs(alpha) / magnitude)

    return PortfolioAttribution(
        n_trades=len(attributions),
        total_return=total,
        market_share=shares[0],
        sector_share=shares[1],
        alpha_share=shares[2],
        mean_beta=float(np.mean([a.beta for a in attributions])),
    )


def information_ratio(alphas: list[float], periods_per_year: int = 252) -> float:
    """Alfa / alfa volatilitesi. Tutarli alfa mi, sansli birkac islem mi?"""
    if len(alphas) < 2:
        return 0.0
    arr = np.asarray(alphas, dtype=float)
    sd = arr.std(ddof=1)
    if sd == 0:
        return 0.0
    return float(arr.mean() / sd * np.sqrt(periods_per_year))
