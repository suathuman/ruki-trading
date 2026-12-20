"""Hedef fizibilite analizi ve iflas olasiligi.

Bu modul bir GORUS bildirmez; bir hedef verildiginde onu tutturmak icin
gereken kazanma orani, R-katsayisi ve islem frekansini hesaplar, sonra
Monte Carlo ile o parametrelerle iflas olasiligini olcer.

Neden gerekli: "ayda 15x" gibi bir hedef sezgisel olarak "agresif" gibi
gorunur; oysa bilesik getiri aritmetigi onu bambaska bir kategoriye
koyar. Aradaki farki tartismak yerine OLCMEK, Bolum 2.3'un ("hedef
pozitif beklenen degerdir, isabet orani degil") dogal devamidir.

Kullanilan iki temel:
  1. Beklenti (expectancy):  E = p*R - (1-p)
     R = ortalama kazanc / ortalama kayip (kayip birimi cinsinden)
  2. Bilesik buyume:  hedef = (1 + gunluk)^gun
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

TRADING_DAYS_PER_MONTH = 21
TRADING_DAYS_PER_YEAR = 252


@dataclass(frozen=True)
class GrowthRequirement:
    """Bir buyume hedefinin donem basi karsiligi."""

    multiple: float
    days: int
    daily_return: float
    per_trade_return: float
    trades: int

    @property
    def annualised(self) -> float:
        """Hedefin yillik bilesik karsiligi.

        Aylik hedefler yillik olceklendiginde genellikle buyuklugu
        gorunur hale gelir.
        """
        return (1 + self.daily_return) ** TRADING_DAYS_PER_YEAR - 1

    def render(self) -> str:
        annual = self.annualised
        annual_text = (
            f"{annual:,.0f}x" if annual < 1e12 else f"{annual:.3e}"
        )
        return (
            f"{self.multiple:.1f}x / {self.days} islem gunu\n"
            f"  gunluk bilesik getiri : %{self.daily_return * 100:.2f}\n"
            f"  islem basina getiri   : %{self.per_trade_return * 100:.2f} "
            f"({self.trades} islem)\n"
            f"  yillik karsiligi      : {annual_text}"
        )


def growth_requirement(
    multiple: float, days: int = TRADING_DAYS_PER_MONTH, trades: int | None = None
) -> GrowthRequirement:
    """Hedef katsayiyi gunluk/islem basi bilesik getiriye cevirir."""
    if multiple <= 0:
        raise ValueError("hedef katsayi pozitif olmali")
    if days <= 0:
        raise ValueError("gun sayisi pozitif olmali")

    daily = multiple ** (1 / days) - 1
    n_trades = trades if trades is not None else days
    per_trade = multiple ** (1 / max(n_trades, 1)) - 1
    return GrowthRequirement(multiple, days, daily, per_trade, n_trades)


@dataclass(frozen=True)
class EdgeRequirement:
    """Hedefe ulasmak icin gereken istatistiksel edge."""

    target_per_trade_return: float
    risk_per_trade: float
    reward_risk: float
    required_win_rate: float
    required_expectancy_r: float
    is_attainable: bool
    note: str = ""

    def render(self) -> str:
        if not self.is_attainable:
            return (
                f"  R={self.reward_risk:.1f}, risk %{self.risk_per_trade * 100:.0f}"
                f"  ->  ULASILAMAZ: {self.note}"
            )
        return (
            f"  R={self.reward_risk:.1f}, risk %{self.risk_per_trade * 100:.0f}"
            f"  ->  gereken kazanma orani %{self.required_win_rate * 100:.1f}"
            f"  (beklenti {self.required_expectancy_r:+.2f}R)"
        )


def required_win_rate(
    target_per_trade_return: float, risk_per_trade: float, reward_risk: float
) -> EdgeRequirement:
    """Islem basina hedef getiri icin gereken kazanma orani.

    Model: her islemde ozkaynagin `risk_per_trade` kadari riske edilir,
    kazanirsan `risk x R`, kaybedersen `risk` kadar kaybedersin.

        beklenen_getiri = risk * (p*R - (1-p))
        p = (hedef/risk + 1) / (R + 1)

    p > 1 cikiyorsa hedef, o risk ve R ile MATEMATIKSEL OLARAK
    ulasilamazdir — her islemi kazansan bile yetmez.
    """
    if risk_per_trade <= 0:
        raise ValueError("risk pozitif olmali")

    needed_r_multiple = target_per_trade_return / risk_per_trade
    p = (needed_r_multiple + 1) / (reward_risk + 1)

    if p > 1.0:
        return EdgeRequirement(
            target_per_trade_return, risk_per_trade, reward_risk, p, needed_r_multiple,
            is_attainable=False,
            note=(
                f"her islemi kazansan bile islem basina en fazla "
                f"%{risk_per_trade * reward_risk * 100:.1f} kazanilir, "
                f"gereken %{target_per_trade_return * 100:.1f}"
            ),
        )
    if p < 0:
        return EdgeRequirement(
            target_per_trade_return, risk_per_trade, reward_risk, 0.0, needed_r_multiple,
            is_attainable=True, note="hedef zaten negatif beklentiyle karsilanir",
        )
    return EdgeRequirement(
        target_per_trade_return, risk_per_trade, reward_risk, p, needed_r_multiple,
        is_attainable=True,
    )


@dataclass
class RuinResult:
    """Monte Carlo iflas/hedef simulasyonu sonucu."""

    n_paths: int
    n_trades: int
    win_rate: float
    reward_risk: float
    risk_per_trade: float
    target_multiple: float
    ruin_threshold: float

    reached_target: int = 0
    ruined: int = 0
    final_equities: np.ndarray = field(default_factory=lambda: np.array([]))

    @property
    def ruin_probability(self) -> float:
        return self.ruined / self.n_paths if self.n_paths else 0.0

    @property
    def target_probability(self) -> float:
        return self.reached_target / self.n_paths if self.n_paths else 0.0

    @property
    def median_final(self) -> float:
        return float(np.median(self.final_equities)) if len(self.final_equities) else 0.0

    @property
    def p05_final(self) -> float:
        return float(np.percentile(self.final_equities, 5)) if len(self.final_equities) else 0.0

    @property
    def p95_final(self) -> float:
        return float(np.percentile(self.final_equities, 95)) if len(self.final_equities) else 0.0

    def render(self, initial_equity: float = 2000.0) -> str:
        return (
            f"  {self.n_paths:,} simulasyon x {self.n_trades} islem "
            f"(kazanma %{self.win_rate * 100:.0f}, R={self.reward_risk:.1f}, "
            f"risk %{self.risk_per_trade * 100:.0f})\n"
            f"    hedefe ulasma  : %{self.target_probability * 100:.2f}\n"
            f"    IFLAS          : %{self.ruin_probability * 100:.2f} "
            f"(ozkaynak < %{self.ruin_threshold * 100:.0f})\n"
            f"    medyan sonuc   : {self.median_final * initial_equity:,.0f} $\n"
            f"    %5 - %95 arasi : {self.p05_final * initial_equity:,.0f} $ - "
            f"{self.p95_final * initial_equity:,.0f} $"
        )


def simulate_ruin(
    win_rate: float,
    reward_risk: float,
    risk_per_trade: float,
    n_trades: int,
    target_multiple: float,
    ruin_threshold: float = 0.2,
    n_paths: int = 20_000,
    seed: int = 42,
) -> RuinResult:
    """Monte Carlo: verilen parametrelerle hedefe ulasma ve iflas olasiligi.

    Args:
        ruin_threshold: baslangic ozkaynaginin bu oranina dusmek iflas
            sayilir (varsayilan %20 — Bolum 11.2'nin %10 drawdown tam
            durus kuralindan cok daha musamahali, yani IYIMSER bir olcum).

    Onemli modelleme notu: bu simulasyon SABIT FRAKSIYONEL bahis
    kullanir (her islemde kalan ozkaynagin yuzdesi). Bu, gercek risk
    motorunun davranisidir ve iflasi tam olarak imkansiz kilar; bu
    yuzden "iflas" burada esik altina dusmek olarak tanimlanir.
    """
    rng = np.random.default_rng(seed)
    equity = np.ones(n_paths)
    reached = np.zeros(n_paths, dtype=bool)
    dead = np.zeros(n_paths, dtype=bool)

    for _ in range(n_trades):
        alive = ~dead
        if not alive.any():
            break
        wins = rng.random(n_paths) < win_rate
        delta = np.where(wins, risk_per_trade * reward_risk, -risk_per_trade)
        equity[alive] *= 1 + delta[alive]
        reached |= equity >= target_multiple
        dead |= equity <= ruin_threshold

    return RuinResult(
        n_paths=n_paths,
        n_trades=n_trades,
        win_rate=win_rate,
        reward_risk=reward_risk,
        risk_per_trade=risk_per_trade,
        target_multiple=target_multiple,
        ruin_threshold=ruin_threshold,
        reached_target=int(reached.sum()),
        ruined=int(dead.sum()),
        final_equities=equity,
    )


def kelly_fraction(win_rate: float, reward_risk: float) -> float:
    """Kelly kriteri: uzun vadede buyumeyi MAKSIMIZE eden bahis orani.

        f* = p - (1-p)/R

    Kelly'nin uzerinde bahis yapmak beklenen buyumeyi DUSURUR ve iflas
    olasiligini artirir — yani "daha agresif" olmak matematiksel olarak
    daha az kazandirir. Pratikte fonlar Kelly'nin yarisini veya
    ceyregini kullanir, cunku tam Kelly bile dayanilmaz drawdown uretir.
    """
    if reward_risk <= 0:
        return 0.0
    f = win_rate - (1 - win_rate) / reward_risk
    return max(0.0, f)


@dataclass
class FeasibilityReport:
    target_multiple: float
    days: int
    growth: GrowthRequirement
    edge_requirements: list[EdgeRequirement] = field(default_factory=list)
    simulations: list[RuinResult] = field(default_factory=list)
    observed_win_rate: float | None = None
    observed_reward_risk: float | None = None
    observed_profit_factor: float | None = None

    def render(self, initial_equity: float = 2000.0) -> str:
        lines = [
            "═" * 72,
            f"HEDEF FIZIBILITE ANALIZI — {initial_equity:,.0f} $ -> "
            f"{initial_equity * self.target_multiple:,.0f} $",
            "═" * 72,
            "",
            "1) BILESIK GETIRI GEREKSINIMI",
            "   " + self.growth.render().replace("\n", "\n   "),
            "",
            "2) GEREKEN EDGE (farkli risk ve R kombinasyonlari)",
        ]
        lines += [r.render() for r in self.edge_requirements]

        if self.simulations:
            lines += ["", "3) MONTE CARLO — hedefe ulasma vs iflas"]
            for sim in self.simulations:
                lines.append(sim.render(initial_equity))
                lines.append("")

        if self.observed_win_rate is not None:
            lines += [
                "4) SISTEMIN GERCEK OLCULEN PERFORMANSI",
                f"   kazanma orani : %{self.observed_win_rate * 100:.1f}",
                f"   R (kazanc/kayip) : {self.observed_reward_risk:.2f}",
                f"   profit factor : {self.observed_profit_factor:.2f}",
            ]
            expectancy = (
                self.observed_win_rate * (self.observed_reward_risk or 0)
                - (1 - self.observed_win_rate)
            )
            lines.append(f"   beklenti : {expectancy:+.3f}R / islem")
            if expectancy <= 0:
                lines.append(
                    "   -> BEKLENTI NEGATIF. Bu durumda pozisyon boyutunu buyutmek "
                    "getiriyi degil, KAYBIN HIZINI artirir."
                )
            else:
                kelly = kelly_fraction(self.observed_win_rate, self.observed_reward_risk or 1.0)
                lines.append(f"   -> Kelly optimal risk: %{kelly * 100:.1f} / islem")

        lines.append("═" * 72)
        return "\n".join(lines)


def analyse_target(
    target_multiple: float,
    days: int = TRADING_DAYS_PER_MONTH,
    trades: int | None = None,
    risk_levels: tuple[float, ...] = (0.01, 0.05, 0.10, 0.25),
    reward_risks: tuple[float, ...] = (1.5, 2.0, 3.0),
    observed: tuple[float, float, float] | None = None,
    n_paths: int = 20_000,
) -> FeasibilityReport:
    """Bir buyume hedefini uctan uca analiz eder.

    Args:
        observed: (kazanma_orani, R, profit_factor) — sistemin gercek
            olculen performansi. Verilirse rapora eklenir.
    """
    growth = growth_requirement(target_multiple, days, trades)
    report = FeasibilityReport(target_multiple, days, growth)

    for risk in risk_levels:
        for rr in reward_risks:
            report.edge_requirements.append(
                required_win_rate(growth.per_trade_return, risk, rr)
            )

    # Ulasilabilir kombinasyonlar icin iflas olasiligini olc.
    for requirement in report.edge_requirements:
        if not requirement.is_attainable or not (0 < requirement.required_win_rate <= 1):
            continue
        report.simulations.append(
            simulate_ruin(
                win_rate=requirement.required_win_rate,
                reward_risk=requirement.reward_risk,
                risk_per_trade=requirement.risk_per_trade,
                n_trades=growth.trades,
                target_multiple=target_multiple,
                n_paths=n_paths,
            )
        )

    if observed:
        report.observed_win_rate, report.observed_reward_risk, report.observed_profit_factor = observed
    return report
