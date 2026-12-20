"""ANA RISK MOTORU (Bolum 11).

Bolum 4'un ALTIN KURALI:
  "Risk motoru zincirin sonundadir ve MUTLAK VETO yetkisine sahiptir.
   Hicbir strateji, hicbir LLM ciktisi, hicbir Reflect hipotezi onu
   atlayamaz."

Bu dosya o kuralin tek uygulama noktasidir. Sisteme pozisyon acan TEK
yol `RiskEngine.evaluate()` ve o yol yalnizca `RiskDecision.approved`
True donduğunde emir uretilmesine izin verir.

Tasarim kararlari:
  1. Motor SAFtir: hicbir yerden veri okumaz, `PortfolioState` ve
     parametrelerle beslenir. Boylece backtest/paper/canli bit bit ayni
     davranir ve property-based testlerle tum girdi uzayi taranabilir.
  2. Kapilar SIRALIDIR ve her biri veto edebilir. Bir kapinin gecilmesi
     sonrakini gevsetmez.
  3. "Emin degilim" durumu REDDIR. Eksik veri, bilinmeyen marj orani,
     hesaplanamayan korelasyon — hepsi muhafazakar tarafa duser.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

from src.config.schema import RiskConfig, RukiConfig
from src.core.types import Signal
from src.features.relative import CorrelationSnapshot, effective_leverage
from src.risk.blackout import BlackoutChecker, BlackoutReason
from src.risk.killswitch import KillSwitch
from src.risk.leverage import LeverageDecision, LeverageEngine
from src.risk.limits import LimitBreach, LimitChecker, PortfolioState
from src.risk.margin_sim import MarginProjection, MarginSimulator
from src.risk.sizing import PositionSize, calculate_size
from src.signals.calibration import CalibrationResult
from src.utils.timeutils import now_utc

log = logging.getLogger(__name__)


class Verdict(str, Enum):
    APPROVE = "approve"
    REJECT = "reject"


class RejectCode(str, Enum):
    """Reddin sebebi. Reflect ve dashboard bu kodlari sayar."""

    KILLSWITCH = "killswitch"
    PAUSED = "paused"
    ACCOUNT_LIMIT = "account_limit"
    BLACKOUT = "blackout"
    REGIME = "regime"
    LEVERAGE_BLOCKED = "leverage_blocked"
    SIZE_NOT_VIABLE = "size_not_viable"
    POSITION_LIMIT = "position_limit"
    MARGIN = "margin"
    CORRELATION = "correlation"
    STOP_CASCADE = "stop_cascade"


@dataclass(frozen=True)
class RiskDecision:
    """Risk motorunun kararinin TAMAMI — gerekcesiyle birlikte.

    Reddedilen sinyaller de kaydedilir (SignalRecord); "maliyet filtresi
    neyi eledi, risk motoru neyi eledi" sorusu ancak boyle cevaplanir.
    """

    verdict: Verdict
    signal: Signal | None = None
    size: PositionSize | None = None
    leverage: LeverageDecision | None = None
    margin: MarginProjection | None = None
    reject_code: RejectCode | None = None
    reasons: list[str] = field(default_factory=list)
    breaches: list[LimitBreach] = field(default_factory=list)
    blackouts: list[BlackoutReason] = field(default_factory=list)
    context: dict = field(default_factory=dict)

    @property
    def approved(self) -> bool:
        return self.verdict is Verdict.APPROVE

    @property
    def primary_reason(self) -> str:
        return self.reasons[0] if self.reasons else ""

    @classmethod
    def reject(cls, code: RejectCode, reason: str, **kwargs) -> RiskDecision:
        return cls(verdict=Verdict.REJECT, reject_code=code, reasons=[reason], **kwargs)

    def __str__(self) -> str:
        if self.approved:
            return f"ONAY: {self.size}"
        return f"RED [{self.reject_code.value if self.reject_code else '?'}]: {self.primary_reason}"


class RiskEngine:
    """Mutlak veto yetkisine sahip son kapi."""

    def __init__(
        self,
        config: RukiConfig,
        blackout: BlackoutChecker,
        kill_switch: KillSwitch,
        leverage_engine: LeverageEngine | None = None,
    ) -> None:
        self.config = config
        self.cfg: RiskConfig = config.risk
        self.blackout = blackout
        self.kill = kill_switch
        self.leverage = leverage_engine or LeverageEngine(config.leverage)
        self.limits = LimitChecker(config.risk)
        self.margin = MarginSimulator(config.risk)

    def evaluate(
        self,
        signal: Signal,
        state: PortfolioState,
        calibration: CalibrationResult,
        sector: str | None = None,
        margin_rate: float | None = None,
        min_deal_size: float = 0.0,
        deal_size_step: float = 0.0,
        regime_multiplier: float = 1.0,
        realized_vol_annual: float | None = None,
        correlations: CorrelationSnapshot | None = None,
        is_halted: bool = False,
        spread_ratio: float | None = None,
        data_age_seconds: float | None = None,
        feed_silence_seconds: float | None = None,
        at: datetime | None = None,
        fx_rate: float = 1.0,
    ) -> RiskDecision:
        """Bir sinyalin pozisyona donusup donusemeyecegine karar verir.

        Kapilar sirayla uygulanir; ilk veto kararı bitirir.

        Args:
            fx_rate: hesap -> enstruman para birimi kuru.

              KRITIK: brokere giden ASIL boyut buradan cikar. Kur
              disaridan verilmezse 1.0 varsayilir ve CHF hesapta USD
              hisse alirken pozisyon %23.6 yanlis olur.

              Bu tam olarak yasandi: kur duzeltmesi once yalnizca
              orkestratordeki "gecici" boyuta uygulanmisti; nihai
              boyutu ureten burasiydi ve duzeltme buraya gelmemisti.
        """
        ts = at or signal.ts or now_utc()
        reasons: list[str] = []

        # --- KAPI 0: kill switch / pause ---
        if self.kill.is_engaged:
            return RiskDecision.reject(
                RejectCode.KILLSWITCH,
                f"kill switch devrede: {self.kill.event}",
                signal=signal,
            )
        if self.kill.is_paused:
            return RiskDecision.reject(
                RejectCode.PAUSED, "sistem duraklatilmis (/pause) — yeni pozisyon yok", signal=signal
            )

        # --- KAPI 1: hesap seviyesi limitler (gun/hafta/drawdown/islem sayisi) ---
        account = self.limits.account_breaches(state)
        if account:
            return RiskDecision(
                verdict=Verdict.REJECT,
                signal=signal,
                reject_code=RejectCode.ACCOUNT_LIMIT,
                reasons=[str(b) for b in account],
                breaches=account,
            )

        # --- KAPI 2: karartmalar (kazanc, makro, seans, halted, spread, bayat veri) ---
        blackouts = self.blackout.check(
            ticker=signal.ticker,
            ts=ts,
            is_halted=is_halted,
            spread_ratio=spread_ratio,
            max_spread_multiple=self.config.data.max_spread_multiple,
            data_age_seconds=data_age_seconds,
            max_staleness_seconds=self.config.data.max_staleness_seconds,
            feed_silence_seconds=feed_silence_seconds,
            max_quote_age_seconds=self.config.data.max_quote_age_seconds,
        )
        if blackouts:
            return RiskDecision(
                verdict=Verdict.REJECT,
                signal=signal,
                reject_code=RejectCode.BLACKOUT,
                reasons=[b.message for b in blackouts],
                blackouts=blackouts,
            )

        # --- KAPI 3: rejim (kriz = yeni pozisyon yok) ---
        if regime_multiplier <= 0.0:
            return RiskDecision.reject(
                RejectCode.REGIME,
                f"rejim {signal.regime.value}: pozisyon boyutu carpani sifir — yeni pozisyon yok",
                signal=signal,
            )

        # --- KAPI 4: dinamik kaldirac (circir + vol hedefleme + kalibrasyon kilidi) ---
        lev = self.leverage.compute(
            confidence=signal.confidence,
            calibration=calibration,
            drawdown_pct=state.drawdown_pct,
            realized_vol_annual=realized_vol_annual,
        )
        reasons.extend(lev.reasons)
        if lev.is_blocked:
            return RiskDecision(
                verdict=Verdict.REJECT,
                signal=signal,
                leverage=lev,
                reject_code=RejectCode.LEVERAGE_BLOCKED,
                reasons=[f"kaldirac merdiveni sifira indi (drawdown {state.drawdown_pct:.2%})", *lev.reasons],
            )

        # --- KAPI 5: pozisyon boyutu ---
        # Kaldirac carpani boyutu YALNIZCA kucultur: Faz 4'te tavan 1.0x
        # oldugu icin carpan hicbir kosulda 1'i asamaz.
        lev_mult = min(1.0, self.leverage.size_multiplier(lev))
        # Kaldirac tavani boyutu KIRPAR (sizing.py'deki uzun nota bakin).
        # Tavan, circirin (drawdown ladder) o anki degeridir — sabit
        # config degeri degil: dususte tavan zaten daralmis olmali ve
        # boyut da onunla daralmali.
        size = calculate_size(
            signal=signal,
            equity=state.equity,
            cfg=self.cfg,
            margin_rate=margin_rate,
            min_deal_size=min_deal_size,
            deal_size_step=deal_size_step,
            regime_multiplier=regime_multiplier,
            leverage_multiplier=lev_mult,
            fx_rate=fx_rate,
            max_leverage=self.leverage.ladder.current_cap,
            existing_notional_account=state.gross_notional,
            # Tek pozisyon tavani TURETILIR: butceyi eszamanli pozisyon
            # sayisina boler. Boylece `max_concurrent_positions` gercekten
            # bir sey ifade eder — onceden kaldirac tavani ondan cok once
            # bagladigi icin olu bir ayardi.
            max_position_leverage=(
                self.leverage.ladder.current_cap / self.cfg.max_concurrent_positions
                if self.cfg.max_concurrent_positions > 0 else None
            ),
            # Marj tamponu da KIRPAR, reddetmez (sizing.py'deki nota bakin).
            max_margin_used_pct=self.cfg.max_margin_used_pct,
            existing_margin_account=state.margin_used,
        )
        if not size.is_viable:
            return RiskDecision(
                verdict=Verdict.REJECT,
                signal=signal,
                size=size,
                leverage=lev,
                reject_code=RejectCode.SIZE_NOT_VIABLE,
                reasons=[size.reason, *reasons],
            )

        # --- KAPI 6: pozisyon seviyesi limitler ---
        breaches = self.limits.position_breaches(
            state=state,
            ticker=signal.ticker,
            sector=sector,
            # HESAP para biriminde: risk limitleri ozkaynagin yuzdesi
            # olarak tanimli ve ozkaynak hesap birimindedir. Enstruman
            # birimindeki degerleri kullanmak, kur farki kadar yanlis
            # limit uygular (CHF/USD'de ~%25).
            risk_usd=size.risk_account,
            notional=size.notional_account,
            margin_required=size.margin_required_account,
            max_leverage=self.leverage.ladder.current_cap,
        )
        if breaches:
            return RiskDecision(
                verdict=Verdict.REJECT,
                signal=signal,
                size=size,
                leverage=lev,
                reject_code=RejectCode.POSITION_LIMIT,
                reasons=[str(b) for b in breaches],
                breaches=breaches,
            )

        # --- KAPI 7: marj projeksiyonu ---
        projection = self.margin.project(
            state=state,
            new_notional=size.notional_account,
            new_margin_rate=margin_rate,
            max_leverage=self.leverage.ladder.current_cap,
        )
        if not projection.is_ok:
            return RiskDecision(
                verdict=Verdict.REJECT,
                signal=signal,
                size=size,
                leverage=lev,
                margin=projection,
                reject_code=RejectCode.MARGIN,
                reasons=[projection.reason, *reasons],
            )

        # --- KAPI 8: korelasyon (Bolum 8.4, 11.3) ---
        corr_ctx: dict = {}
        if correlations is not None and state.positions:
            existing = [p.ticker for p in state.positions]
            max_corr = correlations.max_correlation_with(signal.ticker, existing)
            corr_ctx["max_pairwise_correlation"] = round(max_corr, 4)
            if max_corr > self.cfg.max_correlation_for_new:
                return RiskDecision(
                    verdict=Verdict.REJECT,
                    signal=signal,
                    size=size,
                    leverage=lev,
                    margin=projection,
                    reject_code=RejectCode.CORRELATION,
                    reasons=[
                        f"{signal.ticker} mevcut pozisyonlarla {max_corr:.2f} korele "
                        f"> limit {self.cfg.max_correlation_for_new:.2f} — bu ayni islemi buyutmek olur"
                    ],
                    context=corr_ctx,
                )

            # Efektif kaldirac: korelasyon cezasi uygulanmis brut kaldirac.
            projected_notionals = {**state.notionals(), signal.ticker: size.notional_account}
            avg_corr = correlations.average_pairwise(list(projected_notionals))
            eff = effective_leverage(projected_notionals, state.equity, avg_corr)
            corr_ctx.update(
                {"avg_pairwise_correlation": round(avg_corr, 4), "effective_leverage": round(eff, 4)}
            )
            if eff > self.leverage.ladder.current_cap * (1 + 1e-9):
                return RiskDecision(
                    verdict=Verdict.REJECT,
                    signal=signal,
                    size=size,
                    leverage=lev,
                    margin=projection,
                    reject_code=RejectCode.CORRELATION,
                    reasons=[
                        f"korelasyon cezasi sonrasi efektif kaldirac {eff:.2f}x > "
                        f"limit {self.leverage.ladder.current_cap:.2f}x "
                        f"(ortalama ikili korelasyon {avg_corr:.2f})"
                    ],
                    context=corr_ctx,
                )

        # --- KAPI 9: stop kaskadi ---
        # Tum stoplar ayni anda tetiklenirse drawdown limiti asiliyor mu?
        # Korele bir cokuste bu senaryo teorik degildir.
        total_risk = state.total_risk_at_stops() + size.risk_account
        cascade_dd = (state.peak_equity - (state.equity - total_risk)) / state.peak_equity if state.peak_equity > 0 else 0.0
        if cascade_dd > self.cfg.max_drawdown_pct:
            return RiskDecision(
                verdict=Verdict.REJECT,
                signal=signal,
                size=size,
                leverage=lev,
                margin=projection,
                reject_code=RejectCode.STOP_CASCADE,
                reasons=[
                    f"tum stoplar tetiklenirse drawdown {cascade_dd:.2%} > "
                    f"limit {self.cfg.max_drawdown_pct:.0%} (toplam riskte {total_risk:.2f} $)"
                ],
                context={"cascade_drawdown_pct": round(cascade_dd, 4), "total_risk_usd": round(total_risk, 2)},
            )

        return RiskDecision(
            verdict=Verdict.APPROVE,
            signal=signal,
            size=size,
            leverage=lev,
            margin=projection,
            reasons=reasons,
            context={
                **corr_ctx,
                "cascade_drawdown_pct": round(cascade_dd, 4),
                "leverage_size_multiplier": round(lev_mult, 4),
            },
        )

    def check_account_health(self, state: PortfolioState) -> list[LimitBreach]:
        """Sinyalden bagimsiz hesap sagligi. Orkestrator periyodik cagirir.

        Drawdown limiti asilmissa kill switch'i TETIKLER — bu, Bolum 11.7'nin
        "otomatik" tetikleyicisidir.
        """
        breaches = self.limits.account_breaches(state)
        for b in breaches:
            if b.name == "max_drawdown" and not self.kill.is_engaged:
                self.kill.on_drawdown(state.drawdown_pct, self.cfg.max_drawdown_pct)
        return breaches
