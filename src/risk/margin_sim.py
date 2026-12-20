"""Marj simulasyonu (Bolum 11.5).

Bolum 11.5'in operasyonel gercegi: broker marj cagrisi yaparsa
pozisyonlari O kapatir ve EN KOTU FIYATTAN kapatir. Yani marj tamponu
bir konfor degil, likidasyon sigortasidir.

--- PLANDA COZULEN CELISKI (Bolum 11.2 vs 11.5) ---
Spesifikasyonda tek bir "kaldirac" kavrami vardi ve sayilar tutmuyordu:
20 $ risk + 1.75xATR stop ~ 570 $ nominal, 3 pozisyon ~ 1.700 $ nominal,
ama max_margin_used_pct 0.40 (800 $). Gorunuste imkansiz.

Cozum: bunlar IKI FARKLI olcudur ve ikisi de bagimsiz veto uygular.

  brut kaldirac  = Σ nominal / ozkaynak            <= leverage.max_leverage
  marj kullanimi = Σ (nominal x marj_orani) / ozkaynak <= risk.max_margin_used_pct

Capital.com hisse CFD'sinde marj orani tipik olarak %20 (5:1 tavan)
oldugundan 1.700 $ nominalin gercek marji ~340 $ olur — %17, limitin
altinda. Iki limit birlikte hem asiri maruziyeti hem likidasyon riskini
kapatir.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from src.config.schema import RiskConfig
from src.risk.limits import OpenPosition, PortfolioState


class MarginVerdict(str, Enum):
    OK = "ok"
    REJECT = "reject"


@dataclass(frozen=True)
class MarginProjection:
    """Yeni pozisyon eklendiginde marj tablosunun alacagi hal."""

    verdict: MarginVerdict
    current_margin_usd: float
    projected_margin_usd: float
    margin_limit_usd: float
    buffer_usd: float
    buffer_pct: float
    gross_leverage: float
    reason: str = ""

    @property
    def is_ok(self) -> bool:
        return self.verdict is MarginVerdict.OK

    def __str__(self) -> str:
        return (
            f"marj {self.projected_margin_usd:.2f}/{self.margin_limit_usd:.2f} $ "
            f"(tampon {self.buffer_pct:.1%}), brut kaldirac {self.gross_leverage:.2f}x"
            + (f" — {self.reason}" if self.reason else "")
        )


class MarginSimulator:
    """Yeni pozisyonun marj etkisini ONCEDEN hesaplar."""

    def __init__(self, cfg: RiskConfig) -> None:
        self.cfg = cfg

    def project(
        self,
        state: PortfolioState,
        new_notional: float,
        new_margin_rate: float | None = None,
        max_leverage: float = 1.0,
    ) -> MarginProjection:
        """Bolum 11.5'teki `can_open` mantiginin tam hali.

        Args:
            new_notional: eklenecek pozisyonun nominal degeri.
            new_margin_rate: enstruman marj orani; None ise muhafazakar
                varsayilan (config.default_margin_rate).
        """
        eq = state.equity
        rate = self.cfg.default_margin_rate if new_margin_rate is None else new_margin_rate
        current = state.margin_used
        projected = current + abs(new_notional) * rate
        limit = eq * self.cfg.max_margin_used_pct
        buffer_usd = eq - projected
        buffer_pct = buffer_usd / eq if eq > 0 else -1.0
        gross_lev = (state.gross_notional + abs(new_notional)) / eq if eq > 0 else float("inf")

        if eq <= 0:
            return MarginProjection(
                MarginVerdict.REJECT, current, projected, limit, buffer_usd, buffer_pct,
                gross_lev, "ozkaynak sifir veya negatif",
            )

        # 1) Marj kullanim tavani (marj tamponu %60 korunur).
        if projected > limit * (1 + 1e-9):
            return MarginProjection(
                MarginVerdict.REJECT, current, projected, limit, buffer_usd, buffer_pct,
                gross_lev,
                f"yetersiz marj tamponu: projeksiyon {projected:.2f} $ > limit {limit:.2f} $",
            )

        # 2) Brut kaldirac tavani (faz limiti).
        if gross_lev > max_leverage * (1 + 1e-9):
            return MarginProjection(
                MarginVerdict.REJECT, current, projected, limit, buffer_usd, buffer_pct,
                gross_lev,
                f"brut kaldirac {gross_lev:.2f}x > faz limiti {max_leverage:.2f}x",
            )

        # 3) Brokerin bildirdigi kullanilabilir marj (varsa) — gercek sinir.
        if state.available_margin is not None:
            required_free = eq * (1 - self.cfg.max_margin_used_pct)
            if (state.available_margin - abs(new_notional) * rate) < required_free:
                return MarginProjection(
                    MarginVerdict.REJECT, current, projected, limit, buffer_usd, buffer_pct,
                    gross_lev,
                    "brokerin bildirdigi kullanilabilir marj tamponun altina duser",
                )

        return MarginProjection(
            MarginVerdict.OK, current, projected, limit, buffer_usd, buffer_pct, gross_lev
        )

    def liquidation_distance_pct(self, state: PortfolioState) -> float | None:
        """Likidasyona ne kadar kaldi (ozkaynak yuzdesi olarak).

        Kabaca: mevcut marj gereksinimi ozkaynaga esitlenene kadar
        tasinabilecek zarar. Erken uyari icin; kesin bir broker formulu
        degil, muhafazakar bir tahmin.
        """
        if state.equity <= 0 or not state.positions:
            return None
        maintenance = state.margin_used
        headroom = state.equity - maintenance
        return max(0.0, headroom / state.equity)


def simulate_stop_cascade(state: PortfolioState) -> float:
    """Tum stoplar ayni anda tetiklenirse ozkaynak ne olur.

    Korele bir cokuste (Bolum 8.4) bu senaryo teorik degildir. Risk
    motoru bu sayinin drawdown limitini asip asmadigina bakar.
    """
    return state.equity - state.total_risk_at_stops()


def position_from_size(
    ticker: str, direction, size: float, entry: float, stop: float, sector: str | None,
    opened_at, margin_rate: float,
) -> OpenPosition:
    return OpenPosition(
        ticker=ticker, direction=direction, size=size, entry_price=entry,
        stop_price=stop, sector=sector, opened_at=opened_at, margin_rate=margin_rate,
    )
