"""src/learn/validate.py — execution model, boundaries, archive. No real data/ writes."""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from src.config.schema import LearnConfig
from src.cost.model import CostModel
from src.learn import validate as validate_mod
from src.learn.detector_gen import Condition, Detector
from src.learn.statistics import HypothesisVerdict
from src.learn.validate import (
    DetectorBacktest,
    ValidationReport,
    archive_rejections,
    backtest_detector,
    load_rejections,
    validate_all,
)

N = 300


@pytest.fixture(autouse=True)
def _never_touch_real_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(validate_mod, "REJECTED_ARCHIVE", tmp_path / "default_archive.jsonl")


@pytest.fixture
def cost_model(config):
    return CostModel(config.cost)


def flat_frame(n: int = N) -> pd.DataFrame:
    idx = pd.date_range("2020-01-01", periods=n, freq="D")
    return pd.DataFrame(
        {
            "open": 100.0,
            "high": 100.5,
            "low": 99.5,
            "close": 100.0,
            "volume": 1000.0,
        },
        index=idx,
    )


def fire_at(frame: pd.DataFrame, positions, direction="long", name="d") -> Detector:
    labels = {frame.index[p] for p in positions}
    cond = Condition("fire", "scripted", lambda r: r.name in labels, set())
    return Detector(name, name, [cond], direction=direction)


def run(frame, positions, cost_model, direction="long", **kw):
    det = fire_at(frame, positions, direction)
    return backtest_detector(det, {"T": frame}, cost_model, **kw)


# --- execution model --------------------------------------------------------


def test_flat_frame_atr_is_one(cost_model):
    # guard for the arithmetic below
    from src.features.indicators import decision_frame

    assert decision_frame(flat_frame())["atr_14"].iloc[100] == pytest.approx(1.0)


def test_target_hit_long(cost_model):
    f = flat_frame()
    f.loc[f.index[102], "high"] = 104.0
    bt = run(f, [100], cost_model)
    assert bt.n_signals == 1 and bt.n_symbols == 1
    assert bt.gross_returns[0] == pytest.approx(0.03)  # entry 100, target = +3 ATR
    assert bt.returns[0] < bt.gross_returns[0]  # costs strictly reduce return
    assert bt.total_cost_pct == pytest.approx(bt.gross_returns[0] - bt.returns[0])


def test_stop_hit_long(cost_model):
    f = flat_frame()
    f.loc[f.index[101], "low"] = 95.0
    bt = run(f, [100], cost_model)
    assert bt.gross_returns[0] == pytest.approx(-0.0175)


def test_same_bar_stop_and_target_resolves_to_stop(cost_model):
    f = flat_frame()
    f.loc[f.index[101], ["high", "low"]] = [110.0, 90.0]
    bt = run(f, [100], cost_model)
    assert bt.gross_returns[0] == pytest.approx(-0.0175)  # pessimistic tie-break


def test_timeout_exits_at_close_after_holding_bars(cost_model):
    f = flat_frame()
    f.loc[f.index[105], "close"] = 101.0
    f.loc[f.index[105], "high"] = 101.2  # below target
    bt = run(f, [100], cost_model, holding_bars=5)
    assert bt.gross_returns[0] == pytest.approx(0.01)


def test_stop_beyond_holding_window_is_not_seen(cost_model):
    f = flat_frame()
    f.loc[f.index[106], "low"] = 50.0  # after the 5-bar window
    bt = run(f, [100], cost_model, holding_bars=5)
    assert bt.gross_returns[0] == pytest.approx(0.0)


def test_entry_is_open_of_signal_bar_not_close(cost_model):
    f = flat_frame()
    f.loc[f.index[100], ["open", "high", "low", "close"]] = [102.0, 102.5, 100.0, 100.5]
    bt = run(f, [100], cost_model)
    # entry=open=102 (not close=100.5); next-bar low 99.5 hits stop 102-1.75 -> exit 100.25
    assert bt.gross_returns[0] == pytest.approx((100.25 - 102) / 102)


def test_short_mirrors_long(cost_model):
    f = flat_frame()
    f.loc[f.index[102], "low"] = 96.0
    bt = run(f, [100], cost_model, direction="short")
    assert bt.gross_returns[0] == pytest.approx(0.03)
    f2 = flat_frame()
    f2.loc[f2.index[101], "high"] = 105.0
    assert run(f2, [100], cost_model, direction="short").gross_returns[0] == pytest.approx(-0.0175)


def test_short_pays_borrow_long_does_not(cost_model):
    f = flat_frame()
    long_bt = run(f, [100], cost_model, direction="long")
    short_bt = run(f, [100], cost_model, direction="short")
    assert short_bt.total_cost_pct >= long_bt.total_cost_pct


def test_skips_first_last_bar_and_short_history(cost_model):
    f = flat_frame()
    assert run(f, [0, N - 1], cost_model).n_signals == 0
    short = flat_frame(259)
    assert run(short, [100], cost_model).n_signals == 0
    assert backtest_detector(fire_at(f, [100]), {"T": None}, cost_model).n_signals == 0


def test_overlapping_signals_are_not_stacked(cost_model):
    f = flat_frame()
    # timeout exit at 100+5=105; signals 101..104 fall inside the open trade
    bt = run(f, [100, 101, 102, 103, 104, 105, 106], cost_model, holding_bars=5)
    # first at 100 (exit 105), then 105 (i == last_exit allowed), then 110 would be next
    assert bt.n_signals == 2


def test_max_signals_per_symbol_cap(cost_model):
    f = flat_frame()
    bt = run(f, list(range(20, 280, 10)), cost_model, max_signals_per_symbol=3)
    assert bt.n_signals == 3


def test_no_signal_symbol_not_counted(cost_model):
    f = flat_frame()
    det = fire_at(f, [])
    bt = backtest_detector(det, {"A": f, "B": f}, cost_model)
    assert bt.n_signals == 0 and bt.n_symbols == 0 and bt.sample_size == 0


def test_signals_before_atr_warmup_are_skipped(cost_model):
    assert run(flat_frame(), [3], cost_model).n_signals == 0


def test_backtest_is_deterministic(cost_model):
    f = flat_frame()
    f.loc[f.index[102], "high"] = 104.0
    a = run(f, [100, 120], cost_model)
    b = run(f, [100, 120], cost_model)
    assert a.returns == b.returns


# --- DetectorBacktest properties -------------------------------------------


def bt_with(returns, gross=None):
    return DetectorBacktest(
        detector=Detector("d", "d", []),
        returns=returns,
        gross_returns=gross if gross is not None else list(returns),
    )


def test_profit_factor_values():
    assert bt_with([0.03, -0.01, 0.01, -0.01]).profit_factor == pytest.approx(2.0)
    assert bt_with([0.01, 0.02]).profit_factor == 999.0  # no losses
    assert bt_with([-0.01]).profit_factor == 0.0
    assert bt_with([]).profit_factor == 0.0
    assert bt_with([0.0, 0.0]).profit_factor == 0.0


def test_costs_killed_edge_boundaries():
    assert bt_with([-0.001, 0.0005], gross=[0.02, -0.01]).costs_killed_edge
    # net PF exactly 1.0 and gross > 1 -> killed
    assert bt_with([0.01, -0.01], gross=[0.02, -0.01]).costs_killed_edge
    # gross PF exactly 1.0 -> not "profitable gross"
    assert not bt_with([-0.01, 0.005], gross=[0.01, -0.01]).costs_killed_edge
    # still profitable net
    assert not bt_with([0.02, -0.01], gross=[0.03, -0.01]).costs_killed_edge


def test_sharpe_property_degenerate():
    assert bt_with([0.01]).sharpe == 0.0
    assert bt_with([0.01, 0.03]).sharpe == pytest.approx(0.02 / np.std([0.01, 0.03], ddof=1))


# --- validate_all -----------------------------------------------------------


def edge_universe(n_symbols=30, seed=11):
    """Many symbols; a signal every 10 bars wins +3 ATR w.p. 0.8 else -1.75 ATR."""
    rng = np.random.default_rng(seed)
    data = {}
    for s in range(n_symbols):
        f = flat_frame()
        for p in range(20, 280, 10):
            if rng.random() < 0.8:
                f.loc[f.index[p + 1], "high"] = 104.0
            else:
                f.loc[f.index[p + 1], "low"] = 97.0
        data[f"S{s}"] = f
    return data


def learn_cfg(**kw):
    base = dict(
        enabled=True,
        min_sample_per_hypothesis=200,
        min_profit_factor=1.3,
        multiple_testing_correction="deflated_sharpe",
    )
    base.update(kw)
    return LearnConfig(**base)


def universe_detector(name="edge", direction="long"):
    f = flat_frame()
    labels = {f.index[p] for p in range(20, 280, 10)}
    cond = Condition("fire", "scripted", lambda r: r.name in labels, set())
    return Detector(name, name, [cond], direction=direction)


def test_validate_all_survivor_and_rejects(config, tmp_path):
    data = edge_universe()
    never = Detector("never", "never", [Condition("n", "n", lambda r: False, set())])
    arch = tmp_path / "rej.jsonl"
    report = validate_all([universe_detector(), never], data, config.cost, learn_cfg(), arch)

    assert report.n_hypotheses_tested == 2
    assert [v.name for v in report.survivors] == ["edge"]
    assert report.backtests["edge"].sample_size >= 200
    assert report.survival_rate == 0.5
    rej = load_rejections(arch)
    assert [r["isim"] for r in rej] == ["never"]  # survivors are NOT archived
    assert rej[0]["sinyal_sayisi"] == 0 and "ornek 0" in rej[0]["red_sebebi"]
    assert report.render()


def test_validate_all_min_sample_boundary_from_config(config, tmp_path):
    data = edge_universe()
    det = universe_detector()
    n = validate_all([det], data, config.cost, learn_cfg(), tmp_path / "a.jsonl")
    size = n.backtests["edge"].sample_size
    # cannot lower below 200 via schema; raise above actual size -> rejected on sample
    big = learn_cfg(min_sample_per_hypothesis=size + 1)
    r = validate_all([det], data, config.cost, big, tmp_path / "b.jsonl")
    assert not r.survivors and "ornek" in r.verdicts[0].rejection_reason
    ok = validate_all(
        [det], data, config.cost, learn_cfg(min_sample_per_hypothesis=size), tmp_path / "c.jsonl"
    )
    assert ok.survivors


def test_validate_all_loser_rejected_by_profit_factor(config, tmp_path):
    rng = np.random.default_rng(2)
    data = {}
    for s in range(30):
        f = flat_frame()
        for p in range(20, 280, 10):
            if rng.random() < 0.3:
                f.loc[f.index[p + 1], "high"] = 104.0
            else:
                f.loc[f.index[p + 1], "low"] = 97.0
        data[f"S{s}"] = f
    rep = validate_all(
        [universe_detector("loser")], data, config.cost, learn_cfg(), tmp_path / "l.jsonl"
    )
    assert not rep.survivors
    assert "profit factor" in rep.verdicts[0].rejection_reason


def test_validate_all_trials_counted_over_all_detectors(config, tmp_path, monkeypatch):
    seen = {}
    real = validate_mod.judge_hypothesis

    def spy(**kw):
        seen.setdefault("n_trials", set()).add(kw["n_trials"])
        return real(**kw)

    monkeypatch.setattr(validate_mod, "judge_hypothesis", spy)
    dets = [universe_detector(f"d{i}") for i in range(7)]
    validate_all(dets, edge_universe(3), config.cost, learn_cfg(), tmp_path / "t.jsonl")
    assert seen["n_trials"] == {7}  # never the survivor count / nonempty count


def test_validate_all_empty(config, tmp_path):
    rep = validate_all([], {}, config.cost, learn_cfg(), tmp_path / "e.jsonl")
    assert rep.verdicts == [] and rep.survival_rate == 0.0 and rep.trial_variance == 0.0


def test_more_detectors_make_survival_harder(config, tmp_path):
    """Same edge, padded with nulls: DSR benchmark must not get easier."""
    data = edge_universe()
    solo = validate_all([universe_detector()], data, config.cost, learn_cfg(), tmp_path / "1.jsonl")
    nulls = [
        Detector(f"n{i}", f"n{i}", [Condition("n", "n", lambda r: False, set())]) for i in range(5)
    ]
    many = validate_all(
        [universe_detector(), *nulls], data, config.cost, learn_cfg(), tmp_path / "2.jsonl"
    )
    s = solo.verdicts[0].deflated.benchmark_sharpe
    m = many.verdicts[0].deflated.benchmark_sharpe
    assert m > s  # 6 trials vs 1: the chance-level benchmark must strictly rise


# --- archive ----------------------------------------------------------------


def rejected(name="h", n=10):
    return HypothesisVerdict(name, n, 1.1, 0.01, None, False, "because", {"retest_condition": "x"})


def test_archive_roundtrip_appends(tmp_path):
    p = tmp_path / "sub" / "a.jsonl"
    assert archive_rejections([rejected("a")], None, p) == 1
    assert archive_rejections([rejected("b"), rejected("c")], {}, p) == 2
    assert [r["isim"] for r in load_rejections(p)] == ["a", "b", "c"]
    assert archive_rejections([], None, p) == 0


def test_archive_costs_killed_edge_overrides_reason(tmp_path):
    p = tmp_path / "a.jsonl"
    bt = bt_with([-0.001, 0.0005], gross=[0.02, -0.01])
    bt.n_signals, bt.n_symbols = 2, 1
    archive_rejections([rejected("h")], {"h": bt}, p)
    rec = load_rejections(p)[0]
    assert rec["red_sebebi"] == "maliyetler edge'i yiyor"
    assert rec["brut_profit_factor"] == 2.0 and rec["sinyal_sayisi"] == 2
    assert "spread" in rec["tekrar_test_edilebilir_kosul"]


def test_archive_default_path_is_the_patched_one(tmp_path):
    archive_rejections([rejected("z")])
    assert (tmp_path / "default_archive.jsonl").exists()
    assert load_rejections()[0]["isim"] == "z"


def test_load_rejections_missing_blank_and_corrupt(tmp_path):
    assert load_rejections(tmp_path / "missing.jsonl") == []
    p = tmp_path / "x.jsonl"
    p.write_text(json.dumps({"isim": "ok"}) + "\n\n{broken\n" + json.dumps({"isim": "ok2"}) + "\n")
    assert [r["isim"] for r in load_rejections(p)] == ["ok", "ok2"]


def test_archive_writes_unicode_unescaped(tmp_path):
    p = tmp_path / "u.jsonl"
    v = rejected("支撑")
    archive_rejections([v], None, p)
    assert "支撑" in p.read_text(encoding="utf-8")


# --- report rendering -------------------------------------------------------


def verdicts(n_pass, n_total):
    out = []
    for i in range(n_total):
        ok = i < n_pass
        out.append(HypothesisVerdict(f"h{i}", 300, 1.5, 0.1, None, ok, None if ok else "r" * 120))
    return out


@pytest.mark.parametrize(
    "n_pass,n_total,needle",
    [
        (10, 20, "COK YUKSEK"),  # 50% > 15%
        (0, 20, "Hicbir hipotez gecmedi"),
        (2, 20, "walk-forward"),
        (3, 20, "walk-forward"),  # exactly 15% is not "too high"
    ],
)
def test_render_survival_warnings(n_pass, n_total, needle):
    rep = ValidationReport(verdicts=verdicts(n_pass, n_total), n_hypotheses_tested=n_total)
    assert needle in rep.render()


def test_render_no_survival_commentary_under_20_and_truncates_reason():
    rep = ValidationReport(verdicts=verdicts(1, 5), n_hypotheses_tested=5)
    text = rep.render()
    assert "COK YUKSEK" not in text and "walk-forward" not in text
    assert "r" * 91 not in text and "r" * 90 in text


def test_render_flags_cost_killed_edge():
    v = verdicts(0, 1)
    bt = bt_with([-0.001, 0.0005], gross=[0.02, -0.01])
    rep = ValidationReport(verdicts=v, backtests={"h0": bt}, n_hypotheses_tested=1)
    assert "MALIYETLER EDGE'I YEDI" in rep.render()
