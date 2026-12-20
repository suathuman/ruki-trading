"""Yurutme mekani profilleri — maliyet yapisi mekana gore DEGISIR.

NEDEN AYRI BIR MODUL:
  Bolum 13 tek bir maliyet modeli tanimliyor ve varsayilan degerleri
  Capital.com CFD'sine gore. Ama ayni sinyal farkli mekanlarda cok
  farkli maliyetle yurutulur ve bu fark, bir stratejinin gecip
  gecmedigini belirleyebilir.

  Olculen ornek: PEAD sinyali (5 gunluk long-short, brut +%1.245)
  CFD maliyetiyle 1.22x oranla Bolum 13.2 kapisinda kaliyor. Ayni
  sinyal, komisyonsuz gercek hissede farkli bir maliyet yapisiyla
  karsilasir. Bu modul o karsilastirmayi TAHMINLE degil YAPISAL olarak
  yapar.

BOLUM 11.6 KISITI VE SINIRI:
  Spesifikasyon `cfd_only: true` diyor; gerekcesi acik:
      "Capital.com'da gercek hisse islemlerinde stop loss ve take
       profit ayarlanamiyor."

  Bu kisit STOP'A DAYALI stratejiler icin gecerlidir. Sabit sureli bir
  strateji (or. 5 gun tut, sonra kapat) stop gerektirmez — cikis
  TAKVIMLE belirlenir. Ayrica Alpaca (Bolum 5'te yedek broker olarak
  zaten listeli) gercek hissede bracket emri destekler.

  Yani kisit mekana degil, STRATEJI TIPINE baglidir. Bu modul kisiti
  kaldirmaz; hangi stratejinin hangi mekanda mesru oldugunu ACIK hale
  getirir.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from src.config.schema import CostConfig


class Venue(str, Enum):
    CAPITAL_CFD = "capital_cfd"
    ALPACA_SHARES = "alpaca_shares"


@dataclass(frozen=True)
class VenueProfile:
    """Bir yurutme mekaninin maliyet yapisi."""

    venue: Venue
    name: str
    spread_pct: float
    """Tek yon spread. CFD'de broker geliri buraya gomulu oldugu icin
    dayanak borsadan GENISTIR (Bolum 21.1)."""
    commission_pct: float
    financing_annual: float
    """Long pozisyonda gecelik finansman. Nakit hesapta gercek hisse
    icin 0; CFD'de nominal uzerinden gunluk tahakkuk eder."""
    borrow_annual: float
    supports_broker_stops: bool
    """Broker tarafinda stop/take-profit konabiliyor mu (Bolum 11.6)."""
    notes: str = ""

    def to_cost_config(self, base: CostConfig) -> CostConfig:
        """Bu profili bir `CostConfig`e cevirir.

        Slipaj modeli DEGISMEZ: slipaj mekandan cok emir buyuklugu,
        likidite ve zamanlamayla ilgilidir; mekana gore keyfi
        dusurulmesi olcumu iyimser yapardi.
        """
        return base.model_copy(
            update={
                "default_spread_pct": self.spread_pct,
                "overnight_financing_annual": self.financing_annual,
                "borrow_fee_annual": self.borrow_annual,
            }
        )


# Profiller. Degerler muhafazakar tarafta tutuldu: iyimser bir maliyet
# varsayimi, gecmemesi gereken bir stratejiyi gecirir.
CAPITAL_CFD = VenueProfile(
    venue=Venue.CAPITAL_CFD,
    name="Capital.com CFD",
    spread_pct=0.001,          # %0.1 tek yon — komisyon yok, maliyet burada
    commission_pct=0.0,
    financing_annual=0.075,    # gecelik finansman, nominal uzerinden
    borrow_annual=0.01,
    supports_broker_stops=True,
    notes="Bolum 11.6'nin varsayilani. Spread genis ama broker stop'u var.",
)

ALPACA_SHARES = VenueProfile(
    venue=Venue.ALPACA_SHARES,
    name="Alpaca gercek hisse (komisyonsuz)",
    spread_pct=0.0002,         # %0.02 tek yon — likit buyuk kapitalizasyon
    commission_pct=0.0,
    financing_annual=0.0,      # nakit hesapta long icin finansman YOK
    borrow_annual=0.03,        # aciga satista odunc ucreti (degisken)
    supports_broker_stops=True,
    notes=(
        "Bolum 5'te yedek broker olarak zaten listeli. Gercek hisse: "
        "gecelik finansman yok, spread borsa spread'i. Aciga satis "
        "odunc bulunmasina baglidir ve ucreti degiskendir."
    ),
)

PROFILES: dict[Venue, VenueProfile] = {
    Venue.CAPITAL_CFD: CAPITAL_CFD,
    Venue.ALPACA_SHARES: ALPACA_SHARES,
}


@dataclass(frozen=True)
class VenueComparison:
    """Bir sinyalin iki mekandaki maliyet kapisi sonucu."""

    profile: VenueProfile
    gross_edge: float
    cost: float
    required_ratio: float
    is_short_leg: bool = False

    @property
    def net_edge(self) -> float:
        return self.gross_edge - self.cost

    @property
    def ratio(self) -> float:
        return self.gross_edge / self.cost if self.cost > 0 else 0.0

    @property
    def passes(self) -> bool:
        return self.ratio >= self.required_ratio

    def render(self) -> str:
        verdict = "GECTI" if self.passes else "KALDI"
        return (
            f"  {self.profile.name:<34} maliyet %{self.cost * 100:.3f}  "
            f"net %{self.net_edge * 100:+.3f}  oran {self.ratio:.2f}x  {verdict}"
        )


def compare_venues(
    gross_edge: float,
    base_config: CostConfig,
    holding_days: float,
    price: float = 100.0,
    atr: float | None = None,
    include_short_leg: bool = False,
) -> list[VenueComparison]:
    """Ayni brut edge'i tum mekanlarda maliyet kapisindan gecirir.

    Args:
        gross_edge: maliyet ONCESI beklenen getiri (oran).
        include_short_leg: long-short strateji ise True — iki bacagin
            maliyeti toplanir.
    """
    from src.core.types import Direction
    from src.cost.model import CostModel

    out: list[VenueComparison] = []
    for profile in PROFILES.values():
        model = CostModel(profile.to_cost_config(base_config))
        cost = model.round_trip(
            notional=1.0, price=price, direction=Direction.LONG,
            atr=atr, holding_days=holding_days,
        ).total_usd
        if include_short_leg:
            cost += model.round_trip(
                notional=1.0, price=price, direction=Direction.SHORT,
                atr=atr, holding_days=holding_days,
            ).total_usd
        out.append(
            VenueComparison(
                profile=profile,
                gross_edge=gross_edge,
                cost=cost,
                required_ratio=base_config.min_edge_to_cost_ratio,
                is_short_leg=include_short_leg,
            )
        )
    return out


def render_comparison(
    label: str, comparisons: list[VenueComparison], gross_edge: float
) -> str:
    lines = [
        f"{label}",
        f"  brut edge: %{gross_edge * 100:+.3f}   "
        f"(kapi: edge >= {comparisons[0].required_ratio:.1f}x maliyet)",
    ]
    lines += [c.render() for c in comparisons]
    if not any(c.passes for c in comparisons):
        lines.append("  -> hicbir mekanda kapi gecilmiyor")
    return "\n".join(lines)
