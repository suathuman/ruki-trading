"""Characterization tests for the pure-math research modules:
target_seeker, feasibility and instrument_survey.

None of these read files, databases or the network; they take only scalars,
so "no test-data peeking" reduces to: output is a pure, seeded function of the
arguments. Monte Carlo tests use a small path count and a fixed seed.
"""

from __future__ import annotations

import math

import numpy as np
import pytest
from scipy import stats

from src.analysis import feasibility as fz
from src.analysis import instrument_survey as isv
from src.analysis import target_seeker as ts

# =============================================================================
# target_seeker
# =============================================================================


def test_sharpe_for_target_matches_closed_form():
    for m in (2.0, 5.0, 10.0, 15.0):
        excess = 12 * math.log(m) - 0.04
        req = ts.sharpe_for_target(m)
        assert req.required_sharpe == pytest.approx(math.sqrt(2 * excess))
        assert req.annual_multiple == pytest.approx(m**12)
        # half Kelly grows at (3/8) S^2: plugging the requirement back must give `excess`
        assert 0.375 * req.required_sharpe_half_kelly**2 == pytest.approx(excess)
        assert req.required_sharpe_half_kelly > req.required_sharpe


def test_sharpe_for_target_small_target_clamps_to_zero_excess():
    # 12*ln(1.003) = 0.036 < risk-free 0.04 -> no excess growth needed
    req = ts.sharpe_for_target(1.003, risk_free=0.04)
    assert req.required_sharpe == 0.0 and req.required_sharpe_half_kelly == 0.0
    assert req.is_within_human_achievement


def test_sharpe_for_target_at_or_below_one_is_trivial():
    req = ts.sharpe_for_target(1.0)
    assert (req.required_sharpe, req.required_sharpe_half_kelly) == (0.0, 0.0)
    assert ts.sharpe_for_target(0.5).required_sharpe == 0.0


@pytest.mark.xfail(
    strict=True,
    reason="BUG: src/analysis/target_seeker.py:101-102 returns annual_multiple=monthly_multiple "
    "for monthly_multiple<=1 (a 0.5x month is 0.5**12 annually, not 0.5)",
)
def test_sharpe_for_target_annual_multiple_for_shrinking_target():
    assert ts.sharpe_for_target(0.5).annual_multiple == pytest.approx(0.5**12)


def test_requirement_best_known_comparison():
    req = ts.sharpe_for_target(2.0)
    assert req.best_known_sharpe == 5.0
    assert req.multiple_of_best_known == pytest.approx(req.required_sharpe / 5.0)
    assert req.is_within_human_achievement == (req.required_sharpe <= 5.0)


def test_sharpe_from_edge_hand_computed():
    # p=0.6, R=1: mean=0.2, var=0.6*0.8^2+0.4*1.2^2=0.96
    expected = 0.2 / math.sqrt(0.96) * math.sqrt(34 * 12)
    assert ts.sharpe_from_edge(0.6, 1.0, 34) == pytest.approx(expected)
    assert ts.sharpe_from_edge(0.5, 1.0) == pytest.approx(0.0)
    assert ts.sharpe_from_edge(0.4, 1.0) < 0  # negative edge -> negative Sharpe
    assert ts.sharpe_from_edge(1.0, 2.0) == 0.0  # zero variance guard
    # sqrt(N) scaling
    assert ts.sharpe_from_edge(0.6, 1.0, 136) == pytest.approx(
        2 * ts.sharpe_from_edge(0.6, 1.0, 34)
    )


def test_optimal_frequency_hand_computed_and_cost_gate():
    out = ts.optimal_frequency()
    by_days = {e["holding_days"]: e for e in out["curve"]}
    assert len(out["curve"]) == 9
    g2 = 0.01245 * math.sqrt(2 / 5)
    assert by_days[2.0]["gross_edge_pct"] == pytest.approx(g2)
    assert by_days[2.0]["net_edge_pct"] == pytest.approx(g2 - 0.0024)
    assert by_days[2.0]["cost_ratio"] == pytest.approx(g2 / 0.0024)
    assert by_days[2.0]["passes_cost_gate"] is True  # 3.28x >= 3x
    assert by_days[1.0]["passes_cost_gate"] is False  # 2.32x < 3x
    assert by_days[2.0]["trades_per_month"] == pytest.approx(10.5)
    assert by_days[2.0]["monthly_multiple"] == pytest.approx((1 + g2 - 0.0024) ** 10.5)
    # best = highest monthly multiple among gate-passing rows
    passing = [e for e in out["curve"] if e["passes_cost_gate"]]
    assert out["best"] == max(passing, key=lambda e: e["monthly_multiple"])
    assert out["best"]["holding_days"] == 2.0


def test_optimal_frequency_edge_shrinks_with_sqrt_time_and_cost_is_flat():
    curve = ts.optimal_frequency()["curve"]
    for a, b in zip(curve, curve[1:], strict=False):
        assert b["gross_edge_pct"] < a["gross_edge_pct"]
    assert ts.optimal_frequency(cost_pct=0.5)["best"] is None  # nothing clears the gate
    free = ts.optimal_frequency(cost_pct=0.0)
    assert all(math.isinf(e["cost_ratio"]) and e["passes_cost_gate"] for e in free["curve"])
    negative = [e for e in ts.optimal_frequency(cost_pct=0.02)["curve"] if e["net_edge_pct"] <= 0]
    assert negative and all(e["monthly_multiple"] == 0.0 for e in negative)


def test_render_frequency_marks_gate_and_best():
    text = ts.render_frequency()
    assert "GECER" in text and "kalir" in text and "en hizli frekans" in text
    assert "HICBIR frekans" in ts.render_frequency(cost_pct=0.5)
    assert "ZARAR" in ts.render_frequency(cost_pct=0.02)


def test_minimum_risk_is_seeded_and_self_consistent():
    kw = dict(win_rate=0.6, reward_risk=2.0, trades_per_month=20, paths=2000)
    a = ts.minimum_risk_for_target(3.0, **kw)
    b = ts.minimum_risk_for_target(3.0, **kw)
    assert a == b
    assert a.is_target_reachable and a.hit_probability >= 0.05
    assert 0 < a.best_fraction < 0.95
    assert a.minimum_viable_fraction is not None
    assert a.minimum_viable_fraction <= a.best_fraction + 1e-12
    assert 0.0 <= a.ruin_probability <= 1.0
    assert a.median_outcome > 1.0
    c = ts.minimum_risk_for_target(3.0, seed=24, **kw)
    assert c.hit_probability != a.hit_probability or c.median_outcome != a.median_outcome


def test_minimum_risk_higher_target_is_harder():
    kw = dict(win_rate=0.55, reward_risk=1.5, trades_per_month=20, paths=2000)
    easy = ts.minimum_risk_for_target(1.5, **kw)
    hard = ts.minimum_risk_for_target(8.0, **kw)
    assert easy.hit_probability > hard.hit_probability
    assert easy.minimum_viable_fraction <= (hard.minimum_viable_fraction or 1.0)


def test_minimum_risk_without_edge_is_unreachable():
    res = ts.minimum_risk_for_target(15.0, 0.4, 1.0, trades_per_month=20, paths=2000)
    assert not res.is_target_reachable
    assert res.hit_probability < 0.05


def test_risk_search_result_reachability_threshold():
    mk = lambda p: ts.RiskSearchResult(2.0, 0.1, p, 0.1, 1.0, None)  # noqa: E731
    assert mk(0.05).is_target_reachable and not mk(0.0499).is_target_reachable


def test_portfolio_sharpe_hand_computed_and_ceiling():
    assert ts.portfolio_sharpe(2.0, 4, 0.5) == pytest.approx(2.0 * math.sqrt(4 / 2.5))
    assert ts.portfolio_sharpe(1.5, 9, 0.0) == pytest.approx(4.5)  # sqrt(k) growth
    assert ts.portfolio_sharpe(2.0, 0, 0.3) == 0.0 and ts.portfolio_sharpe(2.0, -3, 0.3) == 0.0
    assert ts.portfolio_sharpe(2.0, 3, -1.0) == 0.0  # non-positive denominator
    # correlated signals converge to S/sqrt(rho) from below
    assert ts.portfolio_sharpe(2.0, 10_000, 0.25) == pytest.approx(4.0, rel=1e-2)
    assert ts.portfolio_sharpe(2.0, 10_000, 0.25) < 4.0
    assert ts.portfolio_sharpe(2.0, 1, 0.9) == pytest.approx(2.0)  # k=1: correlation irrelevant


def test_signals_needed_hand_computed():
    assert ts.signals_needed(4.0, 2.0) == 4  # (4/2)^2
    assert ts.signals_needed(4.0, 2.0, 0.25) is None  # ceiling == target is not enough
    assert ts.signals_needed(3.9, 2.0, 0.25) == 58  # k = 0.75 t^2/(1 - 0.25 t^2), t=3.9/2
    k = ts.signals_needed(3.9, 2.0, 0.25)
    assert ts.portfolio_sharpe(2.0, k, 0.25) >= 3.9 > ts.portfolio_sharpe(2.0, k - 1, 0.25)
    assert ts.signals_needed(1.0, 0.0) is None and ts.signals_needed(1.0, -1.0) is None
    assert ts.signals_needed(100.0, 1.0, max_signals=50) is None  # cap


def test_render_signal_path_contains_ceilings_and_unreachable_cells():
    text = ts.render_signal_path()
    assert "TEK GERCEK YOL" in text and "ULASILMAZ" in text
    assert f"{1.8 / math.sqrt(0.2):>5.2f}" in text  # rho=0.2 ceiling (4.02)
    assert text.count("x ") >= 4


# =============================================================================
# feasibility
# =============================================================================


def test_growth_requirement_trades_and_validation():
    g = fz.growth_requirement(4.0, days=4, trades=2)
    assert g.daily_return == pytest.approx(4 ** (1 / 4) - 1)
    assert g.per_trade_return == pytest.approx(1.0)  # 4^(1/2)-1
    assert g.trades == 2
    assert fz.growth_requirement(2.0, days=10).trades == 10  # defaults to days
    assert fz.growth_requirement(2.0, days=10, trades=0).per_trade_return == pytest.approx(1.0)
    for bad in ((0.0, 5), (-1.0, 5), (2.0, 0), (2.0, -3)):
        with pytest.raises(ValueError):
            fz.growth_requirement(*bad)


def test_growth_annualised_and_render_formats():
    g = fz.growth_requirement(2.0, days=252)
    assert g.annualised == pytest.approx(1.0)
    assert "yillik karsiligi      : 1x" in g.render()
    huge = fz.growth_requirement(15.0, days=21)
    assert "e+" in huge.render()  # scientific notation above 1e12


def test_required_win_rate_boundaries():
    exact = fz.required_win_rate(0.10, 0.05, 2.0)  # p = (2+1)/3 = 1.0 -> attainable
    assert exact.is_attainable and exact.required_win_rate == pytest.approx(1.0)
    over = fz.required_win_rate(0.11, 0.05, 2.0)  # p = 3.2/3 > 1
    assert not over.is_attainable and "ULASILAMAZ" in over.render()
    assert over.required_win_rate > 1.0 and "%10.0" in over.note
    neg = fz.required_win_rate(-0.5, 0.05, 2.0)  # p = (-10+1)/3 < 0
    assert neg.is_attainable and neg.required_win_rate == 0.0 and "negatif" in neg.note
    mid = fz.required_win_rate(0.01, 0.05, 2.0)
    assert mid.required_win_rate == pytest.approx((0.2 + 1) / 3)
    assert mid.required_expectancy_r == pytest.approx(0.2)
    assert "kazanma orani" in mid.render()
    with pytest.raises(ValueError):
        fz.required_win_rate(0.01, 0.0, 2.0)


def test_required_win_rate_is_consistent_with_expectancy_formula():
    req = fz.required_win_rate(0.02, 0.10, 3.0)
    p = req.required_win_rate
    assert 0.10 * (p * 3.0 - (1 - p)) == pytest.approx(0.02)


def test_simulate_ruin_deterministic_extremes():
    always = fz.simulate_ruin(1.0, 1.0, 0.10, 10, target_multiple=2.0, n_paths=200)
    assert always.target_probability == 1.0 and always.ruin_probability == 0.0
    np.testing.assert_allclose(always.final_equities, 1.1**10)
    never = fz.simulate_ruin(0.0, 1.0, 0.5, 10, target_multiple=2.0, n_paths=200)
    assert never.ruin_probability == 1.0 and never.target_probability == 0.0
    # ruin is sticky: equity freezes at the first value <= threshold (0.5^3 = 0.125 <= 0.2)
    np.testing.assert_allclose(never.final_equities, 0.125)
    assert never.median_final == pytest.approx(0.125)


def test_simulate_ruin_threshold_is_inclusive_and_seeded():
    # one 75% loss lands exactly on 0.25 -> counts as ruin at threshold 0.25 (<=)
    hit = fz.simulate_ruin(0.0, 1.0, 0.75, 1, target_multiple=5.0, n_paths=50, ruin_threshold=0.25)
    assert hit.ruin_probability == 1.0
    miss = fz.simulate_ruin(0.0, 1.0, 0.75, 1, target_multiple=5.0, n_paths=50, ruin_threshold=0.2)
    assert miss.ruin_probability == 0.0
    a = fz.simulate_ruin(0.5, 1.5, 0.05, 20, 1.5, n_paths=500, seed=3)
    b = fz.simulate_ruin(0.5, 1.5, 0.05, 20, 1.5, n_paths=500, seed=3)
    assert (a.reached_target, a.ruined) == (b.reached_target, b.ruined)
    np.testing.assert_array_equal(a.final_equities, b.final_equities)
    assert a.p05_final <= a.median_final <= a.p95_final


def test_simulate_ruin_target_is_a_touch_not_a_final_value():
    """`reached` is sticky: a path that touched the target and later fell
    still counts as having reached it."""
    res = fz.simulate_ruin(0.5, 3.0, 0.3, 30, target_multiple=2.0, n_paths=1000, seed=1)
    assert res.reached_target > (res.final_equities >= 2.0).sum()


def test_ruin_result_empty_properties_and_render():
    empty = fz.RuinResult(0, 0, 0.5, 2.0, 0.05, 2.0, 0.2)
    assert (empty.ruin_probability, empty.target_probability) == (0.0, 0.0)
    assert (empty.median_final, empty.p05_final, empty.p95_final) == (0.0, 0.0, 0.0)
    res = fz.simulate_ruin(0.5, 1.5, 0.05, 10, 1.5, n_paths=200)
    assert "simulasyon" in res.render(2000.0) and "IFLAS" in res.render()


def test_kelly_fraction_hand_computed():
    assert fz.kelly_fraction(0.6, 2.0) == pytest.approx(0.6 - 0.4 / 2.0)
    assert fz.kelly_fraction(0.4, 1.0) == 0.0  # clipped, never negative
    assert fz.kelly_fraction(0.9, 0.0) == 0.0 and fz.kelly_fraction(0.9, -1.0) == 0.0


def test_analyse_target_structure_and_simulation_selection():
    rep = fz.analyse_target(
        3.0,
        days=21,
        risk_levels=(0.01, 0.10),
        reward_risks=(2.0, 3.0),
        n_paths=300,
        observed=(0.53, 1.06, 1.1),
    )
    assert len(rep.edge_requirements) == 4
    ok = [r for r in rep.edge_requirements if r.is_attainable and 0 < r.required_win_rate <= 1]
    assert len(rep.simulations) == len(ok)
    assert all(s.n_trades == 21 and s.target_multiple == 3.0 for s in rep.simulations)
    assert (rep.observed_win_rate, rep.observed_reward_risk, rep.observed_profit_factor) == (
        0.53,
        1.06,
        1.1,
    )
    text = rep.render(2000.0)
    assert "2,000 $ -> 6,000 $" in text and "MONTE CARLO" in text
    assert "BEKLENTI NEGATIF" not in text and "Kelly optimal risk" in text


def test_analyse_target_unattainable_combinations_have_no_simulation():
    rep = fz.analyse_target(15.0, days=21, risk_levels=(0.01,), reward_risks=(1.5,), n_paths=100)
    assert not rep.edge_requirements[0].is_attainable and rep.simulations == []
    assert "MONTE CARLO" not in rep.render()


def test_feasibility_report_negative_expectancy_message():
    rep = fz.analyse_target(
        2.0, risk_levels=(0.5,), reward_risks=(3.0,), n_paths=100, observed=(0.4, 1.0, 0.8)
    )
    text = rep.render()
    assert "BEKLENTI NEGATIF" in text and "-0.200R" in text


# =============================================================================
# instrument_survey
# =============================================================================


def _inst(**kw) -> isv.InstrumentClass:
    base = dict(
        name="x",
        max_leverage=5.0,
        typical_daily_vol=0.015,
        round_trip_cost_pct=0.005,
        liquidation_threshold=0.5,
        accessible=True,
    )
    base.update(kw)
    return isv.InstrumentClass(**base)


def test_instrument_class_derived_values():
    i = _inst()
    assert i.effective_daily_vol == pytest.approx(0.075)
    z = (0.5 / 5.0) / 0.015
    assert i.daily_liquidation_probability == pytest.approx(stats.norm.sf(z))
    assert _inst(typical_daily_vol=0.0).daily_liquidation_probability == 0.0
    # more leverage -> closer liquidation -> higher probability
    assert _inst(max_leverage=20.0).daily_liquidation_probability > i.daily_liquidation_probability


def test_instrument_catalogue_sanity():
    assert len(isv.INSTRUMENTS) == 6
    assert len({i.name for i in isv.INSTRUMENTS}) == 6
    assert all(i.max_leverage >= 1 and 0 < i.liquidation_threshold <= 1 for i in isv.INSTRUMENTS)


def test_analyse_instrument_hand_computed_fields():
    inst = _inst()
    a = isv.analyse_instrument(inst, 15.0, 34, win_rate=0.55, reward_risk=2.0, n_paths=500)
    per_trade = 15.0 ** (1 / 34) - 1
    edge = 0.55 * 2.0 - 0.45
    assert a.required_per_trade == pytest.approx(per_trade)
    assert a.required_risk_fraction == pytest.approx((per_trade + 0.005) / edge)
    assert a.max_risk_fraction == pytest.approx(5.0 * 0.015)
    assert a.required_move_pct == pytest.approx(a.required_risk_fraction * 0.015)
    assert a.cost_drag_pct == pytest.approx(0.005 * 34)
    assert a.annual_survival == pytest.approx(a.monthly_survival**12)
    assert 0.0 <= a.monthly_survival <= 1.0


def test_analyse_instrument_is_deterministic():
    inst = _inst()
    a = isv.analyse_instrument(inst, n_paths=500)
    b = isv.analyse_instrument(inst, n_paths=500)
    assert a == b


def test_analyse_instrument_no_edge_is_unreachable_and_dead():
    a = isv.analyse_instrument(_inst(), win_rate=0.3, reward_risk=1.0, n_paths=500)
    assert a.required_risk_fraction == float("inf")
    assert a.move_vs_daily_vol == 999.0
    assert not a.is_reachable and not a.is_sustainable
    assert a.monthly_survival < 1e-6
    assert "---" in a.render() and "ULASILAMAZ" in a.render()


def test_survival_simulation_extremes_and_strict_threshold():
    assert isv._simulate_survival(0.9, 2.0, 0.0, 10, 100) == 0.0  # zero stake -> defined as 0
    assert isv._simulate_survival(0.9, 2.0, float("inf"), 10, 100) == 0.0
    assert isv._simulate_survival(1.0, 1.0, 0.1, 10, 200) == 1.0  # never loses
    assert (
        isv._simulate_survival(0.0, 1.0, 0.5, 10, 200) == 0.0
    )  # first loss 1.0*0.5, third loss 0.125 <= 0.2
    # survival is deterministic for a fixed internal seed
    assert isv._simulate_survival(0.5, 1.5, 0.2, 20, 500) == isv._simulate_survival(
        0.5, 1.5, 0.2, 20, 500
    )


def test_is_reachable_and_sustainable_thresholds():
    def mk(req, mx, annual):
        return isv.TargetAnalysis(
            instrument=_inst(),
            target_multiple=15.0,
            trades_per_month=34,
            required_per_trade=0.08,
            required_move_pct=0.0,
            move_vs_daily_vol=req,
            cost_drag_pct=0.0,
            monthly_survival=0.9,
            annual_survival=annual,
            required_risk_fraction=req,
            max_risk_fraction=mx,
        )

    assert mk(0.20, 0.10, 0.5).is_reachable  # <= 2x max fraction (inclusive)
    assert not mk(0.21, 0.10, 0.5).is_reachable
    assert not mk(1.5, 5.0, 0.5).is_reachable  # > 100% of equity
    assert not mk(float("inf"), 5.0, 0.5).is_reachable
    assert mk(0.1, 0.1, 0.5).is_sustainable and not mk(0.1, 0.1, 0.4999).is_sustainable
    assert "SURDURULEBILIR" in mk(0.1, 0.1, 0.5).render()
    assert "ULASILIR AMA SURDURULEMEZ" in mk(0.1, 0.1, 0.1).render()


def test_survey_covers_all_instruments_and_render_buckets(monkeypatch):
    monkeypatch.setattr(isv, "_simulate_survival", lambda *a, **k: 0.5)
    out = isv.survey(15.0, 34)
    assert [a.instrument.name for a in out] == [i.name for i in isv.INSTRUMENTS]
    text = isv.render_survey(out, 15.0, subtitle="sub")
    assert "ENSTRUMAN TARAMASI" in text and "sub" in text
    reachable = [a for a in out if a.is_reachable]
    assert bool(reachable) == ("ULASILIR AMA SURDURULEMEZ (tek ay" in text)
    # annual survival = 0.5**12 -> never sustainable -> nothing listed as sustainable
    assert "HICBIR ENSTRUMANDA 12 AY SURDURULEBILIR DEGIL" in text


def test_compound_survival_is_exponential():
    assert isv.compound_survival(0.5, 12) == pytest.approx(0.5**12)
    assert isv.compound_survival(0.5, 12) < 0.001
    assert isv.compound_survival(1.0, 99) == 1.0 and isv.compound_survival(0.0, 3) == 0.0
    assert isv.compound_survival(0.8) == pytest.approx(0.8**12)


def test_growth_ceiling_hand_computed():
    out = isv.growth_ceiling(0.6, 2.0, trades_per_month=34, cost_pct=0.0)
    kelly = 0.6 - 0.4 / 2.0
    g = 0.6 * math.log(1 + kelly * 2.0) + 0.4 * math.log(1 - kelly)
    assert out["kelly_fraction"] == pytest.approx(kelly)
    assert out["monthly_multiple"] == pytest.approx(math.exp(g * 34))
    gh = 0.6 * math.log(1 + kelly / 2 * 2.0) + 0.4 * math.log(1 - kelly / 2)
    assert out["half_kelly_monthly"] == pytest.approx(math.exp(gh * 34))
    assert 1.0 < out["half_kelly_monthly"] < out["monthly_multiple"]
    # half Kelly keeps ~75% of full-Kelly log growth
    assert math.log(out["half_kelly_monthly"]) / math.log(out["monthly_multiple"]) == pytest.approx(
        0.75, abs=0.03
    )


def test_growth_ceiling_cost_reduces_and_can_kill_edge():
    free = isv.growth_ceiling(0.55, 1.5, cost_pct=0.0)
    costly = isv.growth_ceiling(0.55, 1.5, cost_pct=0.02)
    assert costly["monthly_multiple"] < free["monthly_multiple"]
    dead = isv.growth_ceiling(0.55, 1.5, cost_pct=2.0)  # net_r <= 0
    assert dead["viable"] is False and dead["monthly_multiple"] == 1.0


def test_edge_sensitivity_and_render_ceiling_text():
    text = isv.edge_sensitivity()
    for label in ("OLCULEN", "IYI bir sistem", "Medallion"):
        assert label in text
    gross = 15.0 ** (1 / 34) - 1 + 0.005
    measured_frac = gross / (0.53 * 1.06 - 0.47)
    assert f"%{measured_frac * 100:>8.1f}" in text  # measured edge needs >100% risk
    assert "IFLAS KESIN" in text and "cok riskli" in text
    ceiling = isv.render_ceiling()
    assert "OLCULEN" in ceiling and "Fantezi" in ceiling and "yari Kelly" in ceiling
