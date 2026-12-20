"""E KATEGORISI DEGISMEZLIK TESTLERI (Bolum 17.3, Bolum 24).

  "E kategorisindeki islemler HICBIR PARAMETREYI DEGISTIRMIYOR (test edildi)"

Bolum 17.3'un tam metni:
  "Pozitif beklenen degerli bir sistemde islemlerin %40-55'i zarar eder ve
   bu tamamen normaldir. Bu ayrimi yapamayan sistem, her kayiptan sonra
   kendini 'duzelterek' EDGE'INI YOK EDER. Insanlarin hesap patlatma
   sebebi tam olarak budur."

Bu, projenin en onemli kavramidir ve burada mekanik olarak ispatlanir.
"""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from src.backtest.metrics import TradeRecord
from src.reflect.taxonomy import (
    Classification,
    ClassificationInputs,
    ErrorCategory,
    ParameterChangeGuard,
    classify,
    distribution,
)


def _trade(pnl: float = -11.0, reason: str = "stop", strategy: str = "trend_breakout") -> TradeRecord:
    return TradeRecord(
        ticker="AAPL", strategy=strategy, regime="trend", direction="long",
        pnl_usd=pnl, entry_price=100.0, exit_price=96.5, size=5.7,
        holding_days=3.0, cost_usd=1.5, spread_usd=0.5, exit_reason=reason,
        confidence=0.6,
    )


# --- E kategorisinin tanimi ----------------------------------------------


def test_temiz_kayip_E_kategorisi():
    """Olculebilir bir hata yoksa: dogru karar, kotu sonuc."""
    result = classify(ClassificationInputs(trade=_trade()))
    assert result.category is ErrorCategory.E
    assert result.category.action == "HICBIR SEY YAPMA"


def test_E_parametre_degisikligine_izin_vermez():
    assert not ErrorCategory.E.allows_parameter_change
    for other in (ErrorCategory.A, ErrorCategory.B, ErrorCategory.C, ErrorCategory.D):
        assert other.allows_parameter_change


# --- Kilit: E yiginlari parametre degistiremez ---------------------------


@pytest.mark.parametrize("n_trades", [1, 10, 50, 200, 1000])
def test_sadece_E_iceren_hicbir_kume_degisiklik_actiramaz(n_trades):
    """KRITIK: kac tane E olursa olsun parametre DEGISMEZ.

    1000 tane E kategorisi kayip bile bir parametreyi degistiremez —
    cunku hepsi 'dogru karar, kotu sonuc'tur.
    """
    guard = ParameterChangeGuard(min_cases=30, cadence_days=28)
    classifications = [classify(ClassificationInputs(trade=_trade())) for _ in range(n_trades)]
    assert all(c.category is ErrorCategory.E for c in classifications)

    allowed, reason = guard.evaluate(classifications, days_since_last_change=365)
    assert not allowed, f"{n_trades} adet E kategorisi degisiklik actirdi"
    assert "E kategorisinde" in reason


def test_E_kategorisi_sayimdan_elenir():
    """E'ler aksiyon sayisina DAHIL EDILMEZ.

    29 aksiyon alinabilir + 100 E = hala esigin altinda.
    """
    guard = ParameterChangeGuard(min_cases=30, cadence_days=28)
    actionable = [
        classify(ClassificationInputs(trade=_trade(), was_partial_fill=True)) for _ in range(29)
    ]
    e_category = [classify(ClassificationInputs(trade=_trade())) for _ in range(100)]

    allowed, reason = guard.evaluate(actionable + e_category, days_since_last_change=365)
    assert not allowed
    assert "29" in reason


def test_esik_gecilince_izin_verilir():
    """Kilit korlugu degil: gercek kanit varsa degisiklige izin verilir."""
    guard = ParameterChangeGuard(min_cases=30, cadence_days=28)
    actionable = [
        classify(ClassificationInputs(trade=_trade(), was_partial_fill=True)) for _ in range(30)
    ]
    allowed, _ = guard.evaluate(actionable, days_since_last_change=30)
    assert allowed


def test_kadans_kurali(guard_days=10):
    """Bolum 17.6: parametre degisikligi en erken 4 haftada bir."""
    guard = ParameterChangeGuard(min_cases=30, cadence_days=28)
    actionable = [
        classify(ClassificationInputs(trade=_trade(), was_partial_fill=True)) for _ in range(50)
    ]
    allowed, reason = guard.evaluate(actionable, days_since_last_change=guard_days)
    assert not allowed and "gun" in reason


def test_filtre_E_yi_atar():
    guard = ParameterChangeGuard(30, 28)
    mixed = (
        [classify(ClassificationInputs(trade=_trade())) for _ in range(10)]
        + [classify(ClassificationInputs(trade=_trade(), was_partial_fill=True)) for _ in range(5)]
    )
    filtered = guard.filter_actionable(mixed)
    assert len(filtered) == 5
    assert all(c.category is not ErrorCategory.E for c in filtered)


# --- Property: E yigini asla degisiklik actirmaz -------------------------


@settings(max_examples=200, deadline=None)
@given(
    n_e=st.integers(min_value=0, max_value=500),
    days=st.integers(min_value=0, max_value=3650),
)
def test_property_E_yigini_asla_degisiklik_actirmaz(n_e, days):
    """ISPAT: yalnizca E iceren HICBIR kume, HICBIR zaman araliginda
    parametre degisikligi actiramaz."""
    guard = ParameterChangeGuard(min_cases=30, cadence_days=28)
    classifications = [classify(ClassificationInputs(trade=_trade())) for _ in range(n_e)]
    allowed, _ = guard.evaluate(classifications, days_since_last_change=days)
    assert not allowed


@settings(max_examples=200, deadline=None)
@given(pnl=st.floats(min_value=-10_000, max_value=-0.01))
def test_property_kayip_buyuklugu_kategoriyi_degistirmez(pnl):
    """Kaybin BUYUKLUGU tek basina bir hata kanitı degildir.

    Buyuk kayip = buyuk hata varsayimi, tam olarak Bolum 17.3'un
    uyardigi sezgidir: sonuca bakip karari yargilamak.
    """
    result = classify(ClassificationInputs(trade=_trade(pnl=pnl)))
    assert result.category is ErrorCategory.E


# --- Digerkategoriler dogru atanir ---------------------------------------


def test_yurutme_hatasi_C():
    partial = classify(ClassificationInputs(trade=_trade(), was_partial_fill=True))
    assert partial.category is ErrorCategory.C

    slippage = classify(ClassificationInputs(
        trade=_trade(), realized_slippage_usd=3.0, modeled_slippage_usd=1.0
    ))
    assert slippage.category is ErrorCategory.C


def test_boyut_hatasi_D():
    result = classify(ClassificationInputs(
        trade=_trade(), risk_pct_used=0.025, risk_pct_limit=0.01
    ))
    assert result.category is ErrorCategory.D


def test_rejim_hatasi_B():
    result = classify(ClassificationInputs(
        trade=_trade(), regime_at_entry="range", strategy_active_regimes={"trend"}
    ))
    assert result.category is ErrorCategory.B


def test_A_kategorisi_tek_islemle_atanmaz():
    """Bolum 17.6: tek islemden strateji mantigi hakkinda cikarim YAPILMAZ.

    A yalnizca kumeleme analizinde bir ORUNTU gorulurse atanir.
    """
    for inputs in (
        ClassificationInputs(trade=_trade()),
        ClassificationInputs(trade=_trade(pnl=-500.0)),
        ClassificationInputs(trade=_trade(), was_partial_fill=True),
    ):
        assert classify(inputs).category is not ErrorCategory.A


def test_kar_eden_islem_siniflandirilmaz():
    result = classify(ClassificationInputs(trade=_trade(pnl=25.0)))
    assert result.category is ErrorCategory.E
    assert "kar etti" in result.rationale


def test_dagilim_tum_kategorileri_icerir():
    dist = distribution([classify(ClassificationInputs(trade=_trade()))])
    assert set(dist) == {"A", "B", "C", "D", "E"}
    assert dist["E"] == 1
