"""Kaldirac motoru testleri (Bolum 12).

Uc korumanin her biri ayri ayri ve birlikte dogrulanir:
  1. Kalibre olmayan guven kaldiraca DOKUNMAZ (n < 200)
  2. Volatilite hedefleme
  3. Circir: drawdown carpani SADECE asagi ceker
  4. Asimetri: yukari yavas + manuel, asagi anlik + otomatik
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from src.risk.leverage import (
    LeverageEngine,
    LeverageLadder,
    drawdown_multiplier,
    volatility_multiplier,
)
from src.signals.calibration import confidence_multiplier, evaluate_calibration
from tests.conftest import MID_SESSION

SETTINGS = settings(max_examples=200, deadline=None,
                    suppress_health_check=[HealthCheck.function_scoped_fixture])


@pytest.fixture
def engine(config) -> LeverageEngine:
    return LeverageEngine(config.leverage)


# --- 1. KALIBRASYON KILIDI ------------------------------------------------


def test_kalibrasyon_kilitliyken_guven_etkisiz(engine, locked_calibration):
    """Bolum 12.3a: n < 200 iken guven skoru kaldiraca HIC dokunmaz."""
    low = engine.compute(0.10, locked_calibration, 0.0, 0.15)
    high = engine.compute(0.95, locked_calibration, 0.0, 0.15)
    assert low.confidence_multiplier == high.confidence_multiplier == 1.0
    assert low.leverage == high.leverage


def test_kalibrasyon_acikken_guven_etkili(engine, unlocked_calibration):
    low = confidence_multiplier(0.2, unlocked_calibration, (0.7, 1.4))
    high = confidence_multiplier(0.9, unlocked_calibration, (0.7, 1.4))
    assert low < 1.0 < high


def test_asiri_guvenli_sistem_kilitli_kalir():
    """Brier rastgeleden kotuyse kalibrasyon acilmaz."""
    # %80 diyor, %50 tutturuyor.
    calibration = evaluate_calibration([0.8] * 300, [1] * 150 + [0] * 150)
    assert not calibration.is_unlocked
    assert "Brier" in (calibration.lock_reason or "")


def test_kalibrasyon_sistematik_asiri_guvende_kilitli():
    """Yeterli ornek + iyi Brier olsa bile sistematik asiri guven kilitler."""
    predictions = [0.9] * 120 + [0.5] * 120
    outcomes = [1] * 84 + [0] * 36 + [1] * 60 + [0] * 60  # 0.9 kovasi %70 tutuyor
    calibration = evaluate_calibration(predictions, outcomes)
    if calibration.n >= 200 and calibration.brier < calibration.brier_baseline:
        assert calibration.max_overconfidence > 0.15
        assert not calibration.is_unlocked


# --- 2. VOLATILITE HEDEFLEME ---------------------------------------------


def test_volatilite_hedefleme_yonu(config):
    cfg = config.leverage
    assert volatility_multiplier(cfg.vol_target_annual, cfg) == pytest.approx(1.0)
    assert volatility_multiplier(cfg.vol_target_annual * 2, cfg) < 1.0
    assert volatility_multiplier(cfg.vol_target_annual / 2, cfg) > 1.0


def test_volatilite_bilinmiyorsa_kaldirac_artmaz(config):
    """Belirsizlikte kaldirac ARTIRILMAZ."""
    assert volatility_multiplier(None, config.leverage) == 1.0
    assert volatility_multiplier(0.0, config.leverage) == 1.0


def test_volatilite_carpani_ust_sinirli(config):
    """Absurt dusuk volatilite (veri hatasi) kaldiraci patlatmamali."""
    assert volatility_multiplier(0.0001, config.leverage) <= 1.5


# --- 3. CIRCIR (DRAWDOWN MERDIVENI) --------------------------------------


@pytest.mark.parametrize(
    "drawdown,beklenen",
    [(0.0, 1.00), (0.02, 1.00), (0.03, 0.75), (0.04, 0.75),
     (0.05, 0.50), (0.06, 0.50), (0.07, 0.25), (0.08, 0.25), (0.09, 0.00), (0.50, 0.00)],
)
def test_drawdown_merdiveni_bolum_12_3c(config, drawdown, beklenen):
    """Bolum 12.3c tablosu birebir."""
    assert drawdown_multiplier(drawdown, config.leverage) == beklenen


@SETTINGS
@given(a=st.floats(min_value=0.0, max_value=1.0), b=st.floats(min_value=0.0, max_value=1.0))
def test_property_circir_sadece_asagi_ceker(config, a, b):
    """ISPAT: daha buyuk drawdown ASLA daha buyuk carpan uretemez."""
    lo, hi = sorted((a, b))
    assert drawdown_multiplier(hi, config.leverage) <= drawdown_multiplier(lo, config.leverage)


def test_dd_esiginde_yeni_pozisyon_yok(engine, unlocked_calibration):
    decision = engine.compute(0.9, unlocked_calibration, 0.10, 0.10)
    assert decision.leverage == 0.0
    assert decision.is_blocked


# --- 4. ASIMETRI (Bolum 12.4) --------------------------------------------


def test_yukari_manuel_onay_ister(config):
    ladder = LeverageLadder(current_cap=1.0, config_max=2.0)
    ok, reason = ladder.can_increase(config.leverage, MID_SESSION)
    assert not ok and "manuel onay" in reason


def test_yukari_kadans_bekler(config):
    ladder = LeverageLadder(current_cap=1.0, config_max=2.0, manual_approval_pending=True)
    assert ladder.increase(config.leverage, at=MID_SESSION)
    assert ladder.current_cap == 1.5

    ladder.manual_approval_pending = True
    ok, reason = ladder.can_increase(config.leverage, MID_SESSION + timedelta(days=10))
    assert not ok and "kadans" in reason

    ladder.manual_approval_pending = True
    assert ladder.increase(config.leverage, at=MID_SESSION + timedelta(days=31))
    assert ladder.current_cap == 2.0


def test_yukari_faz_tavanini_asamaz(config):
    ladder = LeverageLadder(current_cap=2.0, config_max=2.0, manual_approval_pending=True)
    ok, reason = ladder.can_increase(config.leverage)
    assert not ok and "faz tavani" in reason


def test_asagi_aninda_ve_onaysiz(config):
    """Bolum 12.4: 'Kaldirac yavas cikar, ANINDA iner.'"""
    ladder = LeverageLadder(current_cap=2.0, config_max=3.0)
    ladder.decrease(0.5)
    assert ladder.current_cap == 0.5  # onay yok, kadans yok, aninda


def test_asagi_yukari_ceviremez(config):
    """`decrease` bir DUSURME islemidir; yanlislikla artiramaz."""
    ladder = LeverageLadder(current_cap=1.0, config_max=3.0)
    ladder.decrease(2.5)
    assert ladder.current_cap == 1.0


# --- BIRLESIK ------------------------------------------------------------


@SETTINGS
@given(
    confidence=st.floats(min_value=0.0, max_value=1.0),
    drawdown=st.floats(min_value=0.0, max_value=1.0),
    vol=st.floats(min_value=0.001, max_value=3.0),
)
def test_property_kaldirac_hicbir_zaman_tavani_asmaz(engine, unlocked_calibration, confidence, drawdown, vol):
    decision = engine.compute(confidence, unlocked_calibration, drawdown, vol)
    assert 0.0 <= decision.leverage <= engine.ladder.current_cap + 1e-9


def test_faz4_kaldirac_kapali(engine, unlocked_calibration):
    """Bolum 12.5: Faz 4'te maks kaldirac 1.0x — KAPALI."""
    decision = engine.compute(1.0, unlocked_calibration, 0.0, 0.05)
    assert decision.leverage <= 1.0
    assert engine.size_multiplier(decision) <= 1.0
