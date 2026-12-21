"""Characterization tests for src/backtest/walkforward.py.

Pin window layout (train strictly before test, no overlap), the pass/overfit
gate arithmetic, regime-coverage thresholds, report rendering and the
skip-on-ValueError behavior, plus one integration run through the real engine.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pandas as pd
import pytest

from src.backtest.engine import BacktestConfig, BacktestEngine
from src.backtest.metrics import BacktestMetrics
from src.backtest.walkforward import (
    DEFAULT_WINDOWS,
    OOS_DEGRADATION_LIMIT,
    REQUIRED_REGIME_PERIODS,
    WalkForwardReport,
    WindowResult,
    _dt,
    check_regime_coverage,
    run_walkforward,
)
from tests.test_backtest_engine_characterization import (
    ENTRY,
    WARMUP,
    Scripted,
    make_frame,
)


def metrics(pf: float, trades: int = 20) -> BacktestMetrics:
    return BacktestMetrics(
        total_return_pct=0.0,
        cagr=0.0,
        max_drawdown_pct=0.0,
        sharpe=0.0,
        sortino=0.0,
        profit_factor=pf,
        win_rate=0.5,
        avg_win_loss_ratio=1.0,
        longest_losing_streak=1,
        trade_count=trades,
        total_spread_paid=0.0,
        total_cost_paid=0.0,
        final_equity=2000.0,
        initial_equity=2000.0,
    )


def window(is_pf: float, oos_pf: float, oos_trades: int = 20, label: str = "w") -> WindowResult:
    d = datetime(2020, 1, 1, tzinfo=UTC)
    return WindowResult(label, metrics(is_pf), metrics(oos_pf, oos_trades), d, d, d, d)


def days(start: str, end: str) -> pd.DataFrame:
    return pd.DataFrame({"ts": pd.date_range(start, end, freq="D", tz="UTC")})


# --------------------------------------------------------------------------
# window layout
# --------------------------------------------------------------------------


def test_default_windows_train_precedes_test_without_overlap():
    for train_start, train_end, test_start, test_end in DEFAULT_WINDOWS:
        ts, te, os_, oe = (_dt(x) for x in (train_start, train_end, test_start, test_end))
        assert ts < te < os_ < oe  # no lookahead: train fully before test
        assert (os_ - te).days == 1  # test starts the day after train ends


def test_default_windows_roll_forward_by_one_year_and_tests_do_not_overlap():
    assert len(DEFAULT_WINDOWS) == 4
    tests = [(_dt(w[2]), _dt(w[3])) for w in DEFAULT_WINDOWS]
    for (_, prev_end), (next_start, _) in zip(tests, tests[1:], strict=False):
        assert prev_end < next_start
    assert [w[0][:4] for w in DEFAULT_WINDOWS] == ["2018", "2019", "2020", "2021"]
    assert [w[2][:4] for w in DEFAULT_WINDOWS] == ["2022", "2023", "2024", "2025"]


def test_dt_parses_utc_midnight():
    d = _dt("2022-03-04")
    assert d == datetime(2022, 3, 4, tzinfo=UTC)
    assert d.tzinfo is not None
    with pytest.raises(ValueError):
        _dt("04/03/2022")


class FakeResult:
    def __init__(self, m):
        self.metrics = m


class RecordingEngine:
    """Stands in for BacktestEngine: records (start, end) and returns canned PF."""

    def __init__(self, pf_in=2.0, pf_out=1.5, raise_on=()):
        self.calls = []
        self.pf_in, self.pf_out, self.raise_on = pf_in, pf_out, set(raise_on)

    def run(self, data, benchmark, vix, start, end):
        self.calls.append((start, end))
        if start.year in self.raise_on:
            raise ValueError("zaman cizgisi bos")
        # in-sample call comes first of each pair
        pf = self.pf_in if len(self.calls) % 2 == 1 else self.pf_out
        return FakeResult(metrics(pf))


FULL_DATA = {"X": days("2018-01-01", "2026-12-31")}


def test_run_walkforward_calls_train_then_test_per_window_in_order():
    eng = RecordingEngine()
    rep = run_walkforward(eng, FULL_DATA)
    assert len(eng.calls) == 2 * len(DEFAULT_WINDOWS)
    for i, (ts, te, os_, oe) in enumerate(DEFAULT_WINDOWS):
        assert eng.calls[2 * i] == (_dt(ts), _dt(te))
        assert eng.calls[2 * i + 1] == (_dt(os_), _dt(oe))
        assert eng.calls[2 * i][1] < eng.calls[2 * i + 1][0]
    assert [w.label for w in rep.windows] == [
        "2018-2021 -> 2022",
        "2019-2022 -> 2023",
        "2020-2023 -> 2024",
        "2021-2024 -> 2025",
    ]
    w = rep.windows[0]
    assert (w.train_start, w.train_end, w.test_start, w.test_end) == tuple(
        _dt(x) for x in DEFAULT_WINDOWS[0]
    )
    assert w.in_sample.profit_factor == 2.0 and w.out_of_sample.profit_factor == 1.5


def test_run_walkforward_custom_windows_and_benchmarks_forwarded():
    seen = {}

    class E(RecordingEngine):
        def run(self, data, benchmark, vix, start, end):
            seen["b"], seen["v"] = benchmark, vix
            return super().run(data, benchmark, vix, start, end)

    bench, vix = pd.DataFrame({"ts": []}), pd.DataFrame({"ts": []})
    eng = E()
    rep = run_walkforward(
        eng,
        FULL_DATA,
        bench,
        vix,
        windows=[("2019-01-01", "2019-12-31", "2020-01-01", "2020-06-30")],
    )
    assert seen["b"] is bench and seen["v"] is vix
    assert len(rep.windows) == 1 and rep.windows[0].label == "2019-2019 -> 2020"


def test_run_walkforward_skips_window_whose_engine_raises_valueerror():
    eng = RecordingEngine(raise_on={2023})  # 2nd window's train start is 2019, test 2023
    rep = run_walkforward(eng, FULL_DATA)
    assert len(rep.windows) == 3
    assert any("2019-2022 -> 2023: atlandi" in n for n in rep.notes)


def test_run_walkforward_empty_windows_falls_back_and_empty_data_noted():
    # quirk: an explicit empty list is falsy -> silently falls back to DEFAULT_WINDOWS
    rep = run_walkforward(RecordingEngine(), FULL_DATA, windows=[])
    assert len(rep.windows) == len(DEFAULT_WINDOWS)
    rep2 = run_walkforward(RecordingEngine(), {})
    assert not any(rep2.regime_coverage.values())
    assert any("rejim korlugu" in n for n in rep2.notes)


def test_run_walkforward_non_valueerror_propagates():
    class Bad(RecordingEngine):
        def run(self, *a, **k):
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        run_walkforward(Bad(), FULL_DATA)


# --------------------------------------------------------------------------
# regime coverage
# --------------------------------------------------------------------------


def test_regime_coverage_full_and_empty():
    cov = check_regime_coverage(FULL_DATA)
    assert set(cov) == set(REQUIRED_REGIME_PERIODS) and all(cov.values())
    assert check_regime_coverage({}) == dict.fromkeys(REQUIRED_REGIME_PERIODS, False)


def test_regime_coverage_threshold_is_strictly_more_than_20_bars():
    # 2018 Q4 window: exactly 20 daily bars -> NOT covered; 21 -> covered
    d20 = {"X": days("2018-10-01", "2018-10-20")}
    d21 = {"X": days("2018-10-01", "2018-10-21")}
    assert check_regime_coverage(d20)["2018 Q4 satisi"] is False
    assert check_regime_coverage(d21)["2018 Q4 satisi"] is True
    assert check_regime_coverage(d21)["2020 Mart cokusu"] is False


def test_regime_coverage_pools_symbols_and_end_bound_inclusive():
    a = {"A": days("2018-10-01", "2018-10-15"), "B": days("2018-10-01", "2018-10-15")}
    assert check_regime_coverage(a)["2018 Q4 satisi"] is True  # 15 + 15 > 20
    edge = {"X": days("2018-12-31", "2018-12-31")}
    assert check_regime_coverage(edge)["2018 Q4 satisi"] is False  # 1 bar only


def test_regime_coverage_ignores_empty_frames():
    cov = check_regime_coverage({"X": FULL_DATA["X"], "E": pd.DataFrame({"ts": []})})
    assert all(cov.values())


# --------------------------------------------------------------------------
# window / report arithmetic
# --------------------------------------------------------------------------


def test_degradation_ratio_and_overfit_boundary():
    assert window(2.0, 1.0).degradation_ratio == pytest.approx(0.5)
    assert window(2.0, 1.0).is_overfit is False  # exactly 0.5 is NOT overfit (strict <)
    assert window(2.0, 0.99).is_overfit is True
    assert OOS_DEGRADATION_LIMIT == 0.5
    assert window(0.0, 5.0).degradation_ratio == 0.0  # IS PF <= 0 -> ratio 0
    assert window(0.0, 5.0).is_overfit is True
    assert window(-1.0, 5.0).degradation_ratio == 0.0


def test_enough_oos_trades_threshold_is_10():
    assert window(2, 2, 10).has_enough_oos_trades is True
    assert window(2, 2, 9).has_enough_oos_trades is False


def test_report_passed_gate():
    assert WalkForwardReport().passed is False
    assert WalkForwardReport([window(2.0, 1.5)]).passed is True
    # PF exactly 1.2 fails (strict >)
    assert WalkForwardReport([window(2.0, 1.2)]).passed is False
    # overfit window fails even if PF > 1.2
    assert WalkForwardReport([window(5.0, 2.0)]).passed is False
    # thin-sample windows are ignored...
    assert WalkForwardReport([window(2.0, 1.5), window(2.0, 0.1, oos_trades=3)]).passed is True
    # ...but if ALL windows are thin, it cannot pass
    assert WalkForwardReport([window(2.0, 3.0, oos_trades=3)]).passed is False
    # one bad evaluated window sinks the report
    assert WalkForwardReport([window(2.0, 1.5), window(2.0, 1.0)]).passed is False


def test_mean_oos_profit_factor_uses_only_evaluated_windows():
    rep = WalkForwardReport([window(2, 1.0), window(2, 2.0), window(2, 9.0, oos_trades=1)])
    assert rep.mean_oos_profit_factor == pytest.approx(1.5)
    assert WalkForwardReport().mean_oos_profit_factor == 0.0
    assert WalkForwardReport([window(2, 9.0, oos_trades=1)]).mean_oos_profit_factor == 0.0


def test_render_verdict_labels_and_gate_line():
    rep = WalkForwardReport(
        [
            window(2.0, 1.6, label="ok"),
            window(5.0, 2.0, label="over"),
            window(1.5, 1.1, label="low"),
            window(2.0, 3.0, oos_trades=2, label="thin"),
        ],
        regime_coverage={"2018 Q4 satisi": True, "2020 Mart cokusu": False},
        notes=["hello"],
    )
    out = rep.render()
    lines = {
        ln.split()[0]: ln
        for ln in out.splitlines()
        if ln.split() and ln.split()[0] in {"ok", "over", "low", "thin"}
    }
    assert lines["ok"].endswith("gecti")
    assert lines["over"].endswith("OVERFIT")
    assert lines["low"].endswith("PF dusuk")
    assert lines["thin"].endswith("yetersiz ornek")
    assert "kapsandi" in out and "KAPSANMADI" in out
    assert "NOT: hello" in out
    assert "FAZ 1 KAPISI: KALDI" in out
    assert "Ortalama OOS profit factor" in out
    ok = WalkForwardReport([window(2.0, 1.6)]).render()
    assert "FAZ 1 KAPISI: GECTI" in ok and "REJIM KORLUGU" not in ok


# --------------------------------------------------------------------------
# integration with the real engine
# --------------------------------------------------------------------------


def _real_setup(config, calendar):
    # frame covers 2025-01-02 .. 2025-03-26 (60 business days)
    df = make_frame()
    train_signal = df.ts[ENTRY].to_pydatetime()  # 2025-02-27
    test_signal = df.ts[50].to_pydatetime()
    plan = {
        train_signal: dict(stop=3.0, target=6.0, hold=2.0),
        test_signal: dict(stop=3.0, target=6.0, hold=2.0),
    }
    eng = BacktestEngine(
        config, [Scripted(plan)], calendar, BacktestConfig(warmup_bars=WARMUP, solo_mode=True)
    )
    windows = [("2025-02-13", "2025-03-05", "2025-03-06", "2025-03-26")]
    return eng, df, windows


def test_real_engine_walkforward_splits_trades_without_leakage(config, calendar):
    eng, df, windows = _real_setup(config, calendar)
    train_start, train_end, test_start, test_end = (_dt(x) for x in windows[0])
    ins = eng.run({"X": df}, None, None, train_start, train_end)
    oos = eng.run({"X": df}, None, None, test_start, test_end)
    assert len(ins.trades) == 1 and len(oos.trades) == 1
    assert all(t.closed_at <= train_end for t in ins.trades)
    assert all(t.opened_at >= test_start for t in oos.trades)
    assert ins.trades[0].opened_at < oos.trades[0].opened_at
    # equity restarts at initial equity in each window (no carry-over)
    assert ins.metrics.initial_equity == oos.metrics.initial_equity

    rep = run_walkforward(eng, {"X": df}, windows=windows)
    assert len(rep.windows) == 1
    w = rep.windows[0]
    assert w.in_sample.trade_count == 1 and w.out_of_sample.trade_count == 1
    assert w.has_enough_oos_trades is False  # 1 < 10
    assert rep.passed is False
    assert any("rejim korlugu" in n for n in rep.notes)  # synthetic data lacks crisis periods


def test_real_engine_walkforward_window_outside_data_is_skipped_with_note(config, calendar):
    eng, df, _ = _real_setup(config, calendar)
    rep = run_walkforward(
        eng, {"X": df}, windows=[("2010-01-01", "2010-12-31", "2011-01-01", "2011-12-31")]
    )
    assert rep.windows == []
    assert any("atlandi" in n and "zaman cizgisi bos" in n for n in rep.notes)


def test_real_engine_walkforward_deterministic(config, calendar):
    eng, df, windows = _real_setup(config, calendar)
    r1 = run_walkforward(eng, {"X": df}, windows=windows)
    r2 = run_walkforward(eng, {"X": df.copy()}, windows=windows)
    assert r1.render() == r2.render()
    assert r1.windows[0].in_sample == r2.windows[0].in_sample
    assert r1.windows[0].out_of_sample == r2.windows[0].out_of_sample
