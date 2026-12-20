"""Dinamik kaldirac (Bolum 12).

Bolum 12.1'in uyarisi bu modulun tasarimini belirler:

  "Ruki en cok ne zaman 'eminim' der? Piyasa temiz, trend net, volatilite
   dusuk, gostergeler hizali oldugunda. Ama piyasa tam da o anda HERKES
   ICIN temiz gorunur. Rejim kirilmalari tam o anlarda gelir.
   Maksimum guven = maksimum kaldirac = korelasyonun 1'e firladigi anda
   maksimum pozisyon. LTCM'den 2018 Subat volatilite saticilarina kadar
   ayni mekanizma."

Formul:
    kaldirac = temel x f(kalibre_guven) x (hedef_vol/gerceklesen_vol)
               x drawdown_carpani  -> faz ust limitiyle kirpilir

Uc koruma:
  1. Kalibre olmayan guven kaldiraca DOKUNMAZ (n < 200).
  2. Volatilite hedefleme: piyasa "tehlike" derken manuel mudahale gerekmez.
  3. Circir: drawdown carpani SADECE asagi ceker.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from src.config.schema import LeverageConfig
from src.signals.calibration import CalibrationResult, confidence_multiplier
from src.utils.timeutils import ensure_utc, now_utc


@dataclass(frozen=True)
class LeverageDecision:
    """Hesaplanan kaldirac ve tam gerekcesi."""

    leverage: float
    base: float
    confidence_multiplier: float
    vol_multiplier: float
    drawdown_multiplier: float
    phase_cap: float
    calibration_locked: bool
    reasons: list[str]

    @property
    def is_blocked(self) -> bool:
        """Drawdown circiri sifira indiyse yeni pozisyon yok (Bolum 12.3c)."""
        return self.leverage <= 0.0

    def __str__(self) -> str:
        return (
            f"kaldirac {self.leverage:.3f}x = temel {self.base:.2f} "
            f"x guven {self.confidence_multiplier:.2f} "
            f"x vol {self.vol_multiplier:.2f} "
            f"x dd {self.drawdown_multiplier:.2f} (tavan {self.phase_cap:.2f})"
        )


def drawdown_multiplier(drawdown_pct: float, cfg: LeverageConfig) -> float:
    """Circir mekanizmasi (Bolum 12.3c tablosu).

    Merdiven artan `dd` sirasinda; ilk esleşen basamak gecerlidir.
    Config dogrulamasi merdivenin monoton azalan oldugunu garanti eder,
    yani bu fonksiyon kaldiraci ASLA artiramaz.
    """
    dd = max(0.0, drawdown_pct)
    for rung in cfg.drawdown_ladder:
        if dd <= rung.dd:
            return rung.mult
    return cfg.drawdown_ladder[-1].mult


def volatility_multiplier(
    realized_vol_annual: float | None, cfg: LeverageConfig, max_mult: float = 1.5
) -> float:
    """Volatilite hedefleme (Bolum 12.3b).

    Sakin piyasada kaldirac kendiliginden artar, volatilite yukselince
    otomatik duser. Ust sinir 1.5: olculen volatilite absurt dusukse
    (veri hatasi, tatil haftasi) kaldirac patlamamali.
    """
    if realized_vol_annual is None or realized_vol_annual <= 0:
        # Volatilite bilinmiyorsa kaldirac artirmak icin sebep yok.
        return 1.0
    return max(0.25, min(max_mult, cfg.vol_target_annual / realized_vol_annual))


@dataclass
class LeverageLadder:
    """Faz bazli kaldirac tavani ve asimetri kurali (Bolum 12.4, 12.5).

    "Kaldirac yavas cikar, aninda iner."
      Yukari: ayda en fazla bir kademe, pozitif sonuc sarti, MANUEL onay
      Asagi: tek islemde, otomatik
    """

    current_cap: float
    config_max: float
    last_increase_at: datetime | None = None
    manual_approval_pending: bool = False

    def can_increase(self, cfg: LeverageConfig, at: datetime | None = None) -> tuple[bool, str]:
        now = ensure_utc(at) if at else now_utc()
        if self.current_cap >= self.config_max:
            return False, f"zaten faz tavaninda ({self.config_max:.1f}x)"
        if self.last_increase_at is not None:
            elapsed = now - self.last_increase_at
            if elapsed < timedelta(days=cfg.increase_cadence_days):
                remaining = cfg.increase_cadence_days - elapsed.days
                return False, f"kadans dolmadi, {remaining} gun kaldi"
        if cfg.increase_requires_manual_approval and not self.manual_approval_pending:
            return False, "manuel onay bekleniyor (Bolum 12.4: yukari yon elle)"
        return True, "artirilabilir"

    def increase(self, cfg: LeverageConfig, step: float = 0.5, at: datetime | None = None) -> bool:
        ok, _ = self.can_increase(cfg, at)
        if not ok:
            return False
        self.current_cap = min(self.config_max, self.current_cap + step)
        self.last_increase_at = ensure_utc(at) if at else now_utc()
        self.manual_approval_pending = False
        return True

    def decrease(self, to: float) -> None:
        """Asagi yon: aninda, onaysiz, kosulsuz."""
        self.current_cap = max(0.0, min(self.current_cap, to))


class LeverageEngine:
    """Bolum 12.2 formulunun tek uygulama noktasi."""

    def __init__(self, cfg: LeverageConfig) -> None:
        self.cfg = cfg
        self.ladder = LeverageLadder(current_cap=cfg.max_leverage, config_max=cfg.max_leverage)

    def compute(
        self,
        confidence: float,
        calibration: CalibrationResult,
        drawdown_pct: float,
        realized_vol_annual: float | None = None,
    ) -> LeverageDecision:
        reasons: list[str] = []

        conf_mult = confidence_multiplier(confidence, calibration, self.cfg.confidence_band)
        locked = not calibration.is_unlocked
        if locked:
            reasons.append(
                f"guven kaldiraca dokunmuyor — {calibration.lock_reason or 'kalibrasyon kilitli'}"
            )
        else:
            reasons.append(f"kalibre guven {confidence:.2f} -> carpan {conf_mult:.2f}")

        vol_mult = volatility_multiplier(realized_vol_annual, self.cfg)
        if realized_vol_annual:
            reasons.append(
                f"gerceklesen vol {realized_vol_annual:.1%} vs hedef "
                f"{self.cfg.vol_target_annual:.0%} -> carpan {vol_mult:.2f}"
            )

        dd_mult = drawdown_multiplier(drawdown_pct, self.cfg)
        if dd_mult < 1.0:
            reasons.append(f"drawdown {drawdown_pct:.2%} -> circir carpani {dd_mult:.2f}")
        if dd_mult == 0.0:
            reasons.append("YENI POZISYON YOK: drawdown merdiveninin son basamagi")

        raw = self.cfg.base_leverage * conf_mult * vol_mult * dd_mult
        cap = self.ladder.current_cap
        final = min(raw, cap)
        if raw > cap:
            reasons.append(f"faz tavani {cap:.2f}x ile kirpildi (ham {raw:.2f}x)")

        return LeverageDecision(
            leverage=round(max(0.0, final), 4),
            base=self.cfg.base_leverage,
            confidence_multiplier=round(conf_mult, 4),
            vol_multiplier=round(vol_mult, 4),
            drawdown_multiplier=dd_mult,
            phase_cap=cap,
            calibration_locked=locked,
            reasons=reasons,
        )

    def size_multiplier(self, decision: LeverageDecision) -> float:
        """Kaldirac kararinin pozisyon boyutuna etkisi.

        Faz 4'te kaldirac 1.0x ve kilitli oldugu icin bu carpan
        yalnizca ASAGI calisir — drawdown circiri ve volatilite
        hedeflemesi pozisyonu kucultur, buyutmez.
        """
        if self.cfg.base_leverage <= 0:
            return 0.0
        return decision.leverage / self.cfg.base_leverage
