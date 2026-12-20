"""Maliyet motoru testleri (Bolum 13).

Bolum 3.3'un aritmetigi bu testlerin cikis noktasi:
    500 $ nominal, %0.2 gidis-donus spread -> ~1 $
    Yilda 200 islem x 1 $ = 200 $ = hesabin %10'u
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from src.core.types import Direction
from src.cost.filter import CostFilter
from src.cost.model import CostModel, expected_value
from src.cost.realized import RealizedCostTracker, SlippageObservation
from tests.conftest import make_signal


@pytest.fixture
def model(config) -> CostModel:
    return CostModel(config.cost)


@pytest.fixture
def cost_filter(config, model) -> CostFilter:
    return CostFilter(model, config.cost.min_edge_to_cost_ratio)


# --- Bolum 3.3 aritmetigi -------------------------------------------------


def test_bolum_3_3_spread_aritmetigi(model):
    """500 $ nominal, %0.1 tek yon -> gidis-donus 1 $."""
    assert model.spread_cost(500.0, spread_pct=0.001) == pytest.approx(1.0)


def test_yillik_spread_kanamasi(model):
    """Yilda 200 islem x 1 $ = 200 $ = 2.000 $ hesabin %10'u.

    Bu tek hesap, haftalik 8 islem limitinin (Bolum 3.3) gerekcesidir.
    """
    annual = 200 * model.spread_cost(500.0, spread_pct=0.001)
    assert annual == pytest.approx(200.0)
    assert annual / 2000.0 == pytest.approx(0.10)


def test_haftalik_limit_yillik_spreadi_sinirlar(config, model):
    """Haftada 8 islem -> yilda ~416 islem degil; limit bunun icin var."""
    max_annual_trades = config.risk.max_trades_per_week * 52
    cost = max_annual_trades * model.spread_cost(500.0, spread_pct=0.001)
    # Limit olmasa bile en kotu senaryo hesabin %25'ini gecmemeli.
    assert cost / config.capital.initial_equity_usd < 0.25


# --- Yedi kalem ----------------------------------------------------------


def test_yedi_kalem_ayri_ayri_gorunur(model):
    breakdown = model.round_trip(
        notional=500.0, price=100.0, direction=Direction.SHORT, atr=2.0, holding_days=5
    )
    assert breakdown.spread_usd > 0
    assert breakdown.slippage_usd > 0
    assert breakdown.financing_usd > 0
    assert breakdown.borrow_usd > 0, "aciga satista odunc ucreti olmali"
    assert breakdown.commission_usd == 0.0, "Capital.com CFD'de komisyon yok"
    assert breakdown.total_usd == pytest.approx(
        breakdown.spread_usd + breakdown.slippage_usd + breakdown.financing_usd
        + breakdown.borrow_usd + breakdown.fx_usd
    )


def test_long_pozisyonda_odunc_ucreti_yok(model):
    breakdown = model.round_trip(500.0, 100.0, Direction.LONG, holding_days=5)
    assert breakdown.borrow_usd == 0.0


def test_finansman_tutma_suresiyle_artar(model):
    """CFD'de her gece finansman odenir — Kova A'nin CFD'de neden
    mantikli olmadiginin sayisal karsiligi."""
    short = model.round_trip(500.0, 100.0, Direction.LONG, holding_days=1).financing_usd
    long_hold = model.round_trip(500.0, 100.0, Direction.LONG, holding_days=30).financing_usd
    assert long_hold == pytest.approx(short * 30)


def test_fx_varsayilan_olarak_sifir(model):
    """Bolum 13.3: 'Bir kere donustur, USD bakiyesi tut.'"""
    assert model.round_trip(500.0, 100.0, Direction.LONG).fx_usd == 0.0
    assert model.fx_cost(500.0, convert=True) > 0


# --- Altin kural (Bolum 13.2) --------------------------------------------


def test_swing_islem_gecer(cost_filter):
    signal = make_signal(entry=100.0, stop=96.5, target=107.0)
    decision = cost_filter.evaluate(signal, size=5.71, win_probability=0.5)
    assert decision.passed
    assert decision.ratio >= 3.0


def test_scalp_denemesi_elenir(cost_filter):
    """Bolum 13.2: 'Bu tek kural saniyelik al-sat fikrini kendiliginden eler.'"""
    signal = make_signal(entry=100.0, stop=99.5, target=100.7)
    decision = cost_filter.evaluate(signal, size=40.0, win_probability=0.6)
    assert not decision.passed
    assert decision.ratio < 3.0


def test_negatif_beklenen_deger_elenir(cost_filter):
    signal = make_signal(entry=100.0, stop=95.0, target=101.0)
    decision = cost_filter.evaluate(signal, size=4.0, win_probability=0.3)
    assert not decision.passed
    assert "beklenen deger" in decision.reason


def test_sifir_boyut_elenir(cost_filter):
    decision = cost_filter.evaluate(make_signal(), size=0.0)
    assert not decision.passed


def test_kalibre_olmayan_guven_kirpilir(cost_filter):
    """Guven verilmezse iyimser bir olasilik varsayilmaz (maks 0.6)."""
    high = make_signal(confidence=0.95)
    low = make_signal(confidence=0.60)
    d_high = cost_filter.evaluate(high, size=5.71)
    d_low = cost_filter.evaluate(low, size=5.71)
    assert d_high.expected_value_usd == pytest.approx(d_low.expected_value_usd)


def test_beklenen_deger_formulu():
    """BD = p x kazanc - (1-p) x kayip"""
    ev = expected_value(entry=100, stop=95, target=110, size=10, win_probability=0.5)
    assert ev == pytest.approx(0.5 * 100 - 0.5 * 50)


def test_beklenen_deger_gecersiz_olasiligi_reddeder():
    with pytest.raises(ValueError):
        expected_value(100, 95, 110, 10, 1.5)


# --- Gerceklesen slipaj geri beslemesi (Bolum 13.4) ----------------------


def _observation(strategy: str, ts: datetime, filled: float, modeled: float = 1.0):
    return SlippageObservation(
        strategy=strategy, ticker="AAPL", regime="trend", ts=ts,
        expected_price=100.0, filled_price=filled, size=10, direction=Direction.LONG,
        modeled_cost_usd=modeled,
    )


def test_slipaj_isareti_yon_duyarli():
    """Long'da yuksek dolum ALEYHTE, short'ta lehte."""
    base = datetime(2026, 3, 2, 15, tzinfo=__import__("datetime").timezone.utc)
    long_bad = _observation("s", base, filled=100.12)
    assert long_bad.slippage_per_share > 0

    short_good = SlippageObservation(
        strategy="s", ticker="AAPL", regime="trend", ts=base,
        expected_price=100.0, filled_price=100.12, size=10,
        direction=Direction.SHORT, modeled_cost_usd=1.0,
    )
    assert short_good.slippage_per_share < 0


def test_uc_hafta_ihlal_stratejiyi_durdurur(config):
    """Bolum 13.4: 3 hafta ust uste asarsa strateji DURDURULUR."""
    from datetime import timezone

    tracker = RealizedCostTracker(config.cost)
    base = datetime(2026, 3, 2, 15, tzinfo=timezone.utc)
    for week in range(3):
        week_end = base + timedelta(days=7 * week)
        for day in range(4):
            tracker.record(_observation("mean_reversion", week_end - timedelta(days=day), 100.12))
        tracker.evaluate_week(week_end)

    assert tracker.is_disabled("mean_reversion")
    assert tracker.weight_multiplier("mean_reversion") == 0.0


def test_tek_kotu_dolum_ceza_vermez(config):
    """Bolum 17.6 ruhu: tek islemin etkisi sifir."""
    from datetime import timezone

    tracker = RealizedCostTracker(config.cost)
    base = datetime(2026, 3, 2, 15, tzinfo=timezone.utc)
    tracker.record(_observation("trend_breakout", base, 100.50))
    tracker.evaluate_week(base)
    assert tracker.weight_multiplier("trend_breakout") == 1.0


def test_iyi_slipaj_ceza_vermez(config):
    from datetime import timezone

    tracker = RealizedCostTracker(config.cost)
    base = datetime(2026, 3, 2, 15, tzinfo=timezone.utc)
    for day in range(5):
        tracker.record(_observation("trend_breakout", base - timedelta(days=day), 100.001))
    tracker.evaluate_week(base)
    assert not tracker.is_disabled("trend_breakout")
