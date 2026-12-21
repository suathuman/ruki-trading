"""Characterization: position sizing + margin simulator (money math).

Pins CURRENT behaviour of src/risk/sizing.py and src/risk/margin_sim.py.
Invariants: the realised risk never exceeds the risk budget after FX
conversion and lot rounding; rounding is always DOWN; min-lot violations
refuse the trade instead of forcing the size.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from src.core.types import Direction
from src.risk.limits import OpenPosition, PortfolioState
from src.risk.margin_sim import (
    MarginSimulator,
    MarginVerdict,
    position_from_size,
    simulate_stop_cascade,
)
from src.risk.sizing import (
    PositionSize,
    _floor_to_step,
    atr_stop_price,
    calculate_size,
    risk_reward_after_costs,
)
from tests.conftest import make_signal

T0 = datetime(2026, 3, 3, 16, 0, tzinfo=UTC)


@pytest.fixture
def rcfg(config):  # noqa: ANN001
    return config.risk.model_copy(
        update={
            "risk_per_trade_pct": 0.01,
            "min_stop_distance_pct": 0.001,
            "default_margin_rate": 0.20,
            "max_margin_used_pct": 0.40,
        }
    )


# ---------------------------------------------------------------- _floor_to_step


@pytest.mark.parametrize(
    ("size", "step", "expected"),
    [
        (0.3, 0.1, 0.3),  # int(0.3/0.1)=2 bug avoided
        (0.79999, 0.1, 0.7),  # never rounds up
        (1.999999, 1.0, 1.0),
        (7.0, 5.0, 5.0),
        (0.05, 0.1, 0.0),
        (12.349, 0.01, 12.34),
        (0.00099, 0.001, 0.0),
    ],
)
def test_floor_to_step_cases(size, step, expected):  # noqa: ANN001
    assert _floor_to_step(size, step) == pytest.approx(expected)


@settings(deadline=None, max_examples=60)
@given(
    size=st.floats(min_value=0.0, max_value=10_000, allow_nan=False),
    step=st.sampled_from([0.001, 0.01, 0.1, 0.5, 1.0, 5.0]),
)
def test_floor_to_step_never_exceeds_input_and_is_multiple(size, step):  # noqa: ANN001
    out = _floor_to_step(size, step)
    assert out <= size + step * 1e-8  # at most float-noise epsilon
    assert out >= 0
    assert out > size - step - 1e-6  # loses less than one step
    assert abs(out / step - round(out / step)) < 1e-6


# ---------------------------------------------------------------- calculate_size


def test_basic_size_matches_budget_over_stop(rcfg):  # noqa: ANN001
    sig = make_signal(entry=100.0, stop=95.0)
    ps = calculate_size(sig, 10_000.0, rcfg)
    assert ps.is_viable
    assert ps.size == pytest.approx(100 / 5)  # 100 budget / 5 stop
    assert ps.risk_usd == pytest.approx(100.0)
    assert ps.notional_usd == pytest.approx(2000.0)
    assert ps.margin_required_usd == pytest.approx(400.0)  # default 20 %
    assert not ps.leverage_capped


def test_short_direction_uses_absolute_stop_distance(rcfg):  # noqa: ANN001
    sig = make_signal(direction=Direction.SHORT, entry=100.0, stop=105.0, target=90.0)
    ps = calculate_size(sig, 10_000.0, rcfg)
    assert ps.size == pytest.approx(20.0)


@pytest.mark.parametrize("equity", [0.0, -5.0])
def test_non_positive_equity_not_viable(rcfg, equity):  # noqa: ANN001
    ps = calculate_size(make_signal(), equity, rcfg)
    assert not ps.is_viable and ps.size == 0
    assert "ozkaynak" in ps.reason


def test_zero_stop_distance_not_viable(rcfg):  # noqa: ANN001
    sig = make_signal(entry=100.0, stop=95.0)
    object.__setattr__(sig, "stop_price", 100.0)  # Signal() refuses this at construction
    ps = calculate_size(sig, 10_000.0, rcfg)
    assert not ps.is_viable and "stop" in ps.reason


def test_too_tight_stop_rejected(rcfg):  # noqa: ANN001
    cfg = rcfg.model_copy(update={"min_stop_distance_pct": 0.02})
    sig = make_signal(entry=100.0, stop=99.0)  # 1 % < 2 %
    ps = calculate_size(sig, 10_000.0, cfg)
    assert not ps.is_viable and "minimum" in ps.reason
    assert ps.stop_distance == pytest.approx(1.0)


@pytest.mark.parametrize("rate", [0.0, -1.2])
def test_non_positive_fx_rate_refused(rcfg, rate):  # noqa: ANN001
    ps = calculate_size(make_signal(), 10_000.0, rcfg, fx_rate=rate)
    assert not ps.is_viable and "kur" in ps.reason


@pytest.mark.parametrize(("regime", "lev"), [(0.0, 1.0), (1.0, 0.0), (-1.0, 1.0), (1.0, -3.0)])
def test_zero_or_negative_multipliers_zero_budget(rcfg, regime, lev):  # noqa: ANN001
    ps = calculate_size(
        make_signal(), 10_000.0, rcfg, regime_multiplier=regime, leverage_multiplier=lev
    )
    assert not ps.is_viable and "butce" in ps.reason


def test_regime_multiplier_halves_size(rcfg):  # noqa: ANN001
    sig = make_signal(entry=100.0, stop=95.0)
    full = calculate_size(sig, 10_000.0, rcfg)
    half = calculate_size(sig, 10_000.0, rcfg, regime_multiplier=0.5)
    assert half.size == pytest.approx(full.size / 2)


def test_fx_conversion_account_risk_equals_budget(rcfg):  # noqa: ANN001
    """CHF account / USD instrument: risk in ACCOUNT currency == budget."""
    sig = make_signal(entry=100.0, stop=95.0)
    ps = calculate_size(sig, 2000.0, rcfg, fx_rate=1.25)  # 1 CHF = 1.25 USD
    assert ps.size == pytest.approx(20 * 1.25 / 5)
    assert ps.risk_account == pytest.approx(20.0)
    assert ps.notional_account == pytest.approx(ps.notional_usd / 1.25)
    assert ps.margin_required_account == pytest.approx(ps.margin_required_usd / 1.25)


def test_zero_fx_rate_properties_do_not_divide_by_zero():
    ps = PositionSize(1, 100, 10, 1, 20, True, fx_rate=0.0)
    assert ps.notional_account == 0.0
    assert ps.risk_account == 0.0
    assert ps.margin_required_account == 0.0


def test_lot_step_rounds_down_and_risk_never_exceeds_budget(rcfg):  # noqa: ANN001
    sig = make_signal(entry=100.0, stop=97.0)  # budget 20 / 3 = 6.666...
    ps = calculate_size(sig, 2000.0, rcfg, deal_size_step=1.0)
    assert ps.size == 6.0
    assert ps.risk_usd <= 20.0


def test_min_lot_larger_than_budget_refuses_not_forces(rcfg):  # noqa: ANN001
    sig = make_signal(entry=100.0, stop=90.0)  # budget 20 / 10 = 2
    ps = calculate_size(sig, 2000.0, rcfg, min_deal_size=5.0, deal_size_step=1.0)
    assert not ps.is_viable and ps.size == 0
    assert "minimum lot" in ps.reason
    assert "50.00" in ps.reason  # implied risk 5 * 10


def test_min_lot_message_mentions_leverage_clip(rcfg):  # noqa: ANN001
    sig = make_signal(entry=100.0, stop=99.8)
    ps = calculate_size(sig, 2000.0, rcfg, min_deal_size=100.0, max_leverage=1.0)
    assert not ps.is_viable and ps.leverage_capped
    assert "kirpilmisti" in ps.reason


def test_size_exactly_at_min_lot_is_ok(rcfg):  # noqa: ANN001
    sig = make_signal(entry=100.0, stop=90.0)  # raw 2.0
    ps = calculate_size(sig, 2000.0, rcfg, min_deal_size=2.0, deal_size_step=0.5)
    assert ps.is_viable and ps.size == pytest.approx(2.0)


def test_rounds_to_zero_when_no_min_lot(rcfg):  # noqa: ANN001
    sig = make_signal(entry=100.0, stop=60.0)  # raw 0.5, step 1 -> 0
    ps = calculate_size(sig, 2000.0, rcfg, deal_size_step=1.0)
    assert not ps.is_viable and "yuvarlama" in ps.reason


def test_leverage_ceiling_full_returns_no_room(rcfg):  # noqa: ANN001
    ps = calculate_size(
        make_signal(), 2000.0, rcfg, max_leverage=2.0, existing_notional_account=4000.0
    )
    assert not ps.is_viable and "zaten dolu" in ps.reason
    assert ps.requested_size > 0


def test_negative_existing_notional_is_ignored(rcfg):  # noqa: ANN001
    sig = make_signal(entry=100.0, stop=99.0)
    a = calculate_size(sig, 2000.0, rcfg, max_leverage=1.0, existing_notional_account=-5000.0)
    b = calculate_size(sig, 2000.0, rcfg, max_leverage=1.0, existing_notional_account=0.0)
    assert a.size == pytest.approx(b.size)


def test_leverage_cap_converts_headroom_through_fx(rcfg):  # noqa: ANN001
    sig = make_signal(entry=100.0, stop=99.8)  # raw 125 -> 12.5k notional USD
    ps = calculate_size(sig, 2000.0, rcfg, max_leverage=1.0, fx_rate=1.25)
    assert ps.leverage_capped
    assert ps.notional_account <= 2000.0 * 1.0 + 1e-6
    assert ps.requested_size > ps.size


def test_nonpositive_max_leverage_means_no_cap(rcfg):  # noqa: ANN001
    sig = make_signal(entry=100.0, stop=99.0)
    ps = calculate_size(sig, 2000.0, rcfg, max_leverage=0.0)
    assert not ps.leverage_capped


def test_per_position_cap_tighter_than_portfolio(rcfg):  # noqa: ANN001
    sig = make_signal(entry=100.0, stop=99.0)
    ps = calculate_size(sig, 2000.0, rcfg, max_leverage=4.0, max_position_leverage=0.5)
    assert ps.leverage_capped
    assert ps.notional_account == pytest.approx(1000.0, rel=1e-3)


def test_margin_buffer_full_refuses(rcfg):  # noqa: ANN001
    ps = calculate_size(
        make_signal(), 2000.0, rcfg, max_margin_used_pct=0.4, existing_margin_account=800.0
    )
    assert not ps.is_viable and "marj tamponu" in ps.reason


def test_margin_buffer_clips_and_fills_not_exceeds(rcfg):  # noqa: ANN001
    sig = make_signal(entry=100.0, stop=99.0)
    ps = calculate_size(
        sig,
        2000.0,
        rcfg,
        margin_rate=0.5,
        max_margin_used_pct=0.4,
        existing_margin_account=300.0,
        fx_rate=1.0,
    )
    assert ps.leverage_capped
    assert ps.margin_required_account <= 0.4 * 2000.0 - 300.0 + 1e-6


def test_margin_rate_none_uses_config_default(rcfg):  # noqa: ANN001
    sig = make_signal(entry=100.0, stop=95.0)
    a = calculate_size(sig, 10_000.0, rcfg)
    b = calculate_size(sig, 10_000.0, rcfg, margin_rate=rcfg.default_margin_rate)
    assert a.margin_required_usd == pytest.approx(b.margin_required_usd)


def test_str_variants(rcfg):  # noqa: ANN001
    bad = calculate_size(make_signal(), 0.0, rcfg)
    assert str(bad).startswith("uygulanamaz")
    ok = calculate_size(make_signal(entry=100.0, stop=95.0), 10_000.0, rcfg)
    assert "adet" in str(ok) and "kur" not in str(ok)
    fx = calculate_size(make_signal(entry=100.0, stop=95.0), 10_000.0, rcfg, fx_rate=1.25)
    assert "kur 1.2500" in str(fx)
    capped = calculate_size(make_signal(entry=100.0, stop=99.8), 2000.0, rcfg, max_leverage=1.0)
    assert "kirpildi" in str(capped)


@settings(
    deadline=None, max_examples=80, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(
    equity=st.floats(min_value=100, max_value=1_000_000),
    entry=st.floats(min_value=5, max_value=2000),
    stop_pct=st.floats(min_value=0.005, max_value=0.5),
    fx=st.floats(min_value=0.2, max_value=5.0),
    step=st.sampled_from([0.0, 0.01, 0.1, 1.0]),
    min_lot=st.sampled_from([0.0, 0.01, 1.0]),
    max_lev=st.one_of(st.none(), st.floats(min_value=0.5, max_value=5.0)),
)
def test_property_risk_never_exceeds_budget(
    equity, entry, stop_pct, fx, step, min_lot, max_lev, config
):  # noqa: ANN001
    cfg = config.risk.model_copy(
        update={"risk_per_trade_pct": 0.01, "min_stop_distance_pct": 0.001}
    )
    sig = make_signal(entry=entry, stop=entry * (1 - stop_pct), target=entry * 1.5)
    ps = calculate_size(
        sig,
        equity,
        cfg,
        min_deal_size=min_lot,
        deal_size_step=step,
        fx_rate=fx,
        max_leverage=max_lev,
    )
    if not ps.is_viable:
        assert ps.size == 0
        return
    budget_account = equity * 0.01
    assert ps.risk_account <= budget_account * (1 + 1e-6)
    assert ps.size >= min_lot
    if max_lev is not None:
        assert ps.notional_account <= max_lev * equity * (1 + 1e-6)


# ---------------------------------------------------------------- helpers


def test_atr_stop_price_long_short_and_invalid():
    assert atr_stop_price(100, 2, Direction.LONG, 1.5) == pytest.approx(97.0)
    assert atr_stop_price(100, 2, Direction.SHORT, 1.5) == pytest.approx(103.0)
    with pytest.raises(ValueError):
        atr_stop_price(100, 0, Direction.LONG, 1.5)


def test_risk_reward_after_costs_degrades_ratio():
    sig = make_signal(entry=100.0, stop=95.0, target=110.0)  # 2:1 gross
    assert risk_reward_after_costs(sig, 10, 0.0) == pytest.approx(2.0)
    net = risk_reward_after_costs(sig, 10, 10.0)  # (100-10)/(50+10)
    assert net == pytest.approx(1.5)
    assert risk_reward_after_costs(sig, 0, 0.0) == 0.0


# ---------------------------------------------------------------- margin_sim


def _state(equity=2000.0, positions=None, available=None) -> PortfolioState:
    return PortfolioState(
        equity=equity,
        peak_equity=equity,
        positions=positions or [],
        as_of=T0,
        available_margin=available,
    )


def _pos(notional=1000.0, rate=0.2, stop_pct=0.05) -> OpenPosition:
    return position_from_size(
        "AAPL", Direction.LONG, notional / 100.0, 100.0, 100.0 * (1 - stop_pct), "tech", T0, rate
    )


def test_projection_ok_basic(rcfg):  # noqa: ANN001
    proj = MarginSimulator(rcfg).project(_state(), 2000.0, max_leverage=3.0)
    assert proj.is_ok and proj.verdict is MarginVerdict.OK
    assert proj.projected_margin_usd == pytest.approx(400.0)
    assert proj.margin_limit_usd == pytest.approx(800.0)
    assert proj.gross_leverage == pytest.approx(1.0)
    assert "marj" in str(proj)


def test_projection_rejects_margin_cap_but_allows_exact_boundary(rcfg):  # noqa: ANN001
    sim = MarginSimulator(rcfg)
    exact = sim.project(_state(), 4000.0, max_leverage=5.0)  # 800 == limit
    assert exact.is_ok
    over = sim.project(_state(), 4001.0, max_leverage=5.0)
    assert not over.is_ok and "marj tamponu" in over.reason
    assert "marj tamponu" in str(over) or "yetersiz" in str(over)


def test_projection_uses_abs_notional_for_shorts(rcfg):  # noqa: ANN001
    sim = MarginSimulator(rcfg)
    assert sim.project(_state(), -2000.0, max_leverage=3).projected_margin_usd == pytest.approx(
        400.0
    )


def test_projection_new_rate_override(rcfg):  # noqa: ANN001
    proj = MarginSimulator(rcfg).project(_state(), 1000.0, new_margin_rate=0.5, max_leverage=3)
    assert proj.projected_margin_usd == pytest.approx(500.0)


def test_projection_gross_leverage_veto(rcfg):  # noqa: ANN001
    state = _state(positions=[_pos(1000.0)])
    proj = MarginSimulator(rcfg).project(state, 1500.0, max_leverage=1.0)
    assert not proj.is_ok and "brut kaldirac" in proj.reason
    assert proj.gross_leverage == pytest.approx(1.25)


def test_projection_default_max_leverage_is_one(rcfg):  # noqa: ANN001
    assert not MarginSimulator(rcfg).project(_state(), 2100.0).is_ok


def test_projection_includes_existing_margin(rcfg):  # noqa: ANN001
    state = _state(positions=[_pos(3000.0)])  # margin 600
    proj = MarginSimulator(rcfg).project(state, 2000.0, max_leverage=5.0)  # +400 -> 1000 > 800
    assert not proj.is_ok
    assert proj.current_margin_usd == pytest.approx(600.0)


def test_projection_broker_available_margin_veto(rcfg):  # noqa: ANN001
    sim = MarginSimulator(rcfg)
    # required_free = 2000 * 0.6 = 1200 ; avail - 400 must stay >= 1200
    assert sim.project(_state(available=1600.0), 2000.0, max_leverage=3).is_ok
    low = sim.project(_state(available=1599.0), 2000.0, max_leverage=3)
    assert not low.is_ok and "brokerin" in low.reason


def test_projection_non_positive_equity_rejected(rcfg):  # noqa: ANN001
    for eq in (0.0, -100.0):
        proj = MarginSimulator(rcfg).project(_state(equity=eq), 100.0, max_leverage=3)
        assert not proj.is_ok and "ozkaynak" in proj.reason
        assert proj.buffer_pct == -1.0


def test_liquidation_distance(rcfg):  # noqa: ANN001
    sim = MarginSimulator(rcfg)
    assert sim.liquidation_distance_pct(_state()) is None  # no positions
    assert sim.liquidation_distance_pct(_state(equity=0.0, positions=[_pos()])) is None
    d = sim.liquidation_distance_pct(_state(positions=[_pos(5000.0)]))  # margin 1000
    assert d == pytest.approx(0.5)
    wiped = sim.liquidation_distance_pct(_state(equity=500.0, positions=[_pos(5000.0)]))
    assert wiped == 0.0  # clamped, never negative


def test_stop_cascade_and_position_from_size():
    state = _state(positions=[_pos(1000.0, stop_pct=0.05), _pos(2000.0, stop_pct=0.10)])
    # risk at stops: 10*5 + 20*10 = 250
    assert simulate_stop_cascade(state) == pytest.approx(2000.0 - 250.0)
    p = _pos(1000.0)
    assert p.margin_rate == 0.2 and p.sector == "tech" and p.opened_at == T0
