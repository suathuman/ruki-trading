"""Hedef fizibilite ve agresif profil kilidi testleri.

Bu dosya iki seyi ispatlar:
  1. Buyume hedefi aritmetigi dogru hesaplaniyor
  2. Agresif parametreler CANLIDA yuklenemiyor
"""

from __future__ import annotations

import pytest

from src.analysis.feasibility import (
    growth_requirement,
    kelly_fraction,
    required_win_rate,
    simulate_ruin,
)


# --- Bilesik buyume aritmetigi -------------------------------------------


def test_15x_bir_ayda_gunluk_gereksinim():
    """2.000 -> 30.000 $ = 21 islem gununde gunluk %13.76 bilesik."""
    g = growth_requirement(15.0, days=21)
    assert g.daily_return == pytest.approx(0.1376, abs=0.001)
    assert (1 + g.daily_return) ** 21 == pytest.approx(15.0, rel=1e-6)


def test_buyume_gereksinimi_bileşik():
    g = growth_requirement(2.0, days=10)
    assert (1 + g.daily_return) ** 10 == pytest.approx(2.0, rel=1e-9)


def test_gecersiz_hedef_reddedilir():
    with pytest.raises(ValueError):
        growth_requirement(0.0)
    with pytest.raises(ValueError):
        growth_requirement(2.0, days=0)


# --- Gereken edge --------------------------------------------------------


def test_dusuk_riskle_yuksek_hedef_ULASILAMAZ():
    """KRITIK: %1 risk ve R=3 ile islem basina en fazla %3 kazanilir.

    Islem basina %8.3 gerektiren bir hedef, her islemi kazansan bile
    tutturulamaz. Bu bir olasilik meselesi degil, aritmetik.
    """
    g = growth_requirement(15.0, days=21, trades=34)
    req = required_win_rate(g.per_trade_return, risk_per_trade=0.01, reward_risk=3.0)
    assert not req.is_attainable
    assert "her islemi kazansan bile" in req.note


def test_yuksek_riskle_hedef_matematiksel_olarak_mumkun():
    g = growth_requirement(15.0, days=21, trades=34)
    req = required_win_rate(g.per_trade_return, risk_per_trade=0.10, reward_risk=3.0)
    assert req.is_attainable
    assert 0.4 < req.required_win_rate < 0.5


def test_gereken_kazanma_orani_formulu():
    """Basabas: R=2 icin %33.3 kazanma orani gerekir."""
    req = required_win_rate(target_per_trade_return=0.0, risk_per_trade=0.01, reward_risk=2.0)
    assert req.required_win_rate == pytest.approx(1 / 3, abs=1e-9)


# --- Monte Carlo ---------------------------------------------------------


def test_negatif_beklentide_agresiflik_iflasi_hizlandirir():
    """ISPAT: negatif beklentide risk artirmak hedefe degil SIFIRA goturur.

    Bu, projenin en pahali dersinin sayisal karsiligi.
    """
    # Olculen gercek performans: kazanma %24, R 1.25 -> beklenti -0.46R
    low = simulate_ruin(0.2424, 1.25, 0.05, n_trades=34, target_multiple=15.0, n_paths=4000)
    high = simulate_ruin(0.2424, 1.25, 0.25, n_trades=34, target_multiple=15.0, n_paths=4000)

    assert low.target_probability == 0.0
    assert high.target_probability == 0.0
    assert high.ruin_probability > low.ruin_probability
    assert high.ruin_probability > 0.9, "cok agresif risk iflasi neredeyse kesin kilmali"


def test_pozitif_beklentide_hedef_mumkun():
    """Kontrol testi: beklenti pozitifse hedef ulasilabilir olmali."""
    result = simulate_ruin(0.55, 2.5, 0.10, n_trades=34, target_multiple=5.0, n_paths=4000)
    assert result.target_probability > 0.05


def test_iflas_esigi_calisir():
    result = simulate_ruin(0.0, 2.0, 0.5, n_trades=20, target_multiple=10.0, n_paths=500)
    assert result.ruin_probability == pytest.approx(1.0)


# --- Kelly ---------------------------------------------------------------


def test_kelly_negatif_edgede_sifir():
    """Negatif beklentide optimal bahis SIFIRDIR — yani islem yapmamak."""
    assert kelly_fraction(0.24, 1.25) == 0.0


def test_kelly_pozitif_edgede_makul():
    f = kelly_fraction(0.55, 2.0)
    assert 0.0 < f < 0.5
    assert f == pytest.approx(0.55 - 0.45 / 2.0)


# --- Agresif profil kilidi ----------------------------------------------


def _aggressive_config(environment: str):
    import pathlib

    import yaml

    from src.config.loader import CONFIG_DIR, _deep_merge
    from src.config.schema import RukiConfig

    base = yaml.safe_load((CONFIG_DIR / "base.yaml").read_text())
    overlay = yaml.safe_load((CONFIG_DIR / "demo_aggressive.yaml").read_text())
    merged = _deep_merge(base, overlay)
    merged["environment"] = environment
    return RukiConfig.model_validate(merged)


def test_agresif_profil_demoda_yuklenir():
    cfg = _aggressive_config("demo")
    assert cfg.risk.risk_per_trade_pct == 0.05
    assert cfg.risk.max_concurrent_positions == 8
    assert cfg.leverage.max_leverage == 3.0


def test_agresif_profil_canlida_REDDEDILIR():
    """KRITIK: aynı dosya `environment: live` ile yuklenemez.

    Kopyala-yapistir bir saniyede olur; sinir sema seviyesinde.
    """
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="agresif parametreler yasak"):
        _aggressive_config("live")


def test_agresif_profil_paperda_da_reddedilir():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        _aggressive_config("paper")


def test_agresif_profil_degismezleri_korur():
    """Agresiflik su dortunu ASLA gevsetmez."""
    cfg = _aggressive_config("demo")
    assert cfg.execution.bracket_required is True          # Bolum 11.6
    assert cfg.validation.trust_capital_demo_pnl is False  # Bolum 15.3
    assert cfg.leverage.calibration_min_trades == 200      # Bolum 12.3a
    assert cfg.leverage.decrease_immediate is True         # Bolum 12.4
    assert cfg.reflect.single_trade_influence == 0         # Bolum 17.6
    assert cfg.reflect.param_change_cadence_days >= 28     # Bolum 17.6


def test_agresif_profil_kaldirac_tavanini_asmaz():
    """Bolum 12.5: 'Ruki 3.0x'i asmaz' — agresif profilde bile."""
    cfg = _aggressive_config("demo")
    assert cfg.leverage.max_leverage <= 3.0


def test_agresif_profil_ws_limitini_asmaz():
    """Capital.com 40 enstruman siniri agresiflikle degismez."""
    cfg = _aggressive_config("demo")
    assert cfg.universe.max_symbols_streamed <= 40
