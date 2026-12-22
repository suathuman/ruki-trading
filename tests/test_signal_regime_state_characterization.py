"""Characterization: aggregator, regime detection, risk state store round trip."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

import pandas as pd
import pytest

from src.backtest.paper_engine import PaperEngineState
from src.config.schema import Regime
from src.core.types import Direction, MarketContext
from src.features.regime import (
    RegimeState,
    detect_regime,
    ema_aligned,
    regime_series,
)
from src.risk.state_store import RiskStateError, RiskStateStore, default_path
from src.signals.aggregator import (
    Abstention,
    AggregatedSignal,
    MuteVerdict,
    SignalAggregator,
    liquidity_multiplier,
    regime_fit_multiplier,
)
from tests.conftest import make_signal


def _ctx(regime: Regime = Regime.TREND, extras: dict | None = None, **feat) -> MarketContext:
    return MarketContext(
        ticker="AAPL",
        ts=datetime(2026, 3, 3, 16, 0, tzinfo=UTC),
        decision=pd.Series(feat, dtype=float),
        regime=regime,
        extras=extras or {},
    )


# --------------------------------------------------------------- aggregator


class TestAggregate:
    def test_no_signals_abstains(self):
        out = SignalAggregator(0.5, {}).aggregate(_ctx(), [])
        assert isinstance(out, Abstention) and out.candidates == 0

    def test_conflicting_directions_abstain_before_scoring(self):
        agg = SignalAggregator(0.1, {"a": 1.0, "b": 1.0})
        sigs = [
            make_signal(strategy="a", direction=Direction.LONG, confidence=0.9),
            make_signal(strategy="b", direction=Direction.SHORT, confidence=0.9),
        ]
        out = agg.aggregate(_ctx(), sigs)
        assert isinstance(out, Abstention)
        assert out.candidates == 2 and "zit yonde" in out.reason
        assert out.best_score == 0.0

    def test_below_threshold_reports_score(self):
        agg = SignalAggregator(0.65, {"a": 1.0})
        out = agg.aggregate(_ctx(), [make_signal(strategy="a", confidence=0.6)])
        assert isinstance(out, Abstention)
        assert out.best_score == pytest.approx(0.6) and "0.600" in out.reason

    def test_threshold_is_inclusive(self):
        agg = SignalAggregator(0.6, {"a": 1.0})
        out = agg.aggregate(_ctx(), [make_signal(strategy="a", confidence=0.6)])
        assert isinstance(out, AggregatedSignal)

    def test_crisis_abstains_even_with_huge_score(self):
        agg = SignalAggregator(0.1, {"a": 5.0})
        out = agg.aggregate(_ctx(Regime.CRISIS), [make_signal(strategy="a", confidence=0.9)])
        assert isinstance(out, Abstention) and "crisis" in out.reason
        assert out.best_score == 0.0  # score * 0

    def test_wide_spread_abstains(self):
        agg = SignalAggregator(0.1, {"a": 1.0})
        out = agg.aggregate(_ctx(extras={"spread_ratio": 3.0}), [make_signal(strategy="a")])
        assert isinstance(out, Abstention) and "spread" in out.reason

    def test_unknown_strategy_weight_is_zero(self):
        out = SignalAggregator(0.1, {}).aggregate(_ctx(), [make_signal(strategy="ghost")])
        assert isinstance(out, Abstention) and out.best_score == 0.0

    def test_scores_sum_not_average_for_confluence(self):
        agg = SignalAggregator(0.65, {"a": 0.5, "b": 0.5})
        sigs = [
            make_signal(strategy="a", confidence=0.7),
            make_signal(strategy="b", confidence=0.7),
        ]
        out = agg.aggregate(_ctx(), sigs)
        assert isinstance(out, AggregatedSignal)
        assert out.is_confluent and out.score == pytest.approx(0.7)
        assert out.contributors == ["a", "b"]
        assert out.components["regime_multiplier"] == 1.0

    def test_merge_long_picks_tightest_stop_nearest_target(self):
        agg = SignalAggregator(0.1, {"a": 1.0, "b": 0.5})
        s1 = make_signal(strategy="a", confidence=0.9, stop=95.0, target=110.0)
        s2 = make_signal(strategy="b", confidence=0.9, stop=97.0, target=106.0)
        out = agg.aggregate(_ctx(), [s1, s2])
        sig = out.signal
        assert sig.stop_price == 97.0 and sig.target_price == 106.0
        assert sig.strategy == "a+b"
        assert sig.confidence == 0.9  # capped at 0.9
        assert "[a]" in sig.rationale.neden_calismali
        assert sig.features["aggregate_score"] == pytest.approx(out.score, abs=1e-3)

    def test_merge_short_picks_tightest_stop_nearest_target(self):
        agg = SignalAggregator(0.1, {"a": 1.0, "b": 1.0})
        kw = dict(direction=Direction.SHORT, confidence=0.5)
        s1 = make_signal(strategy="a", stop=105.0, target=90.0, **kw)
        s2 = make_signal(strategy="b", stop=103.0, target=94.0, **kw)
        sig = agg.aggregate(_ctx(), [s1, s2]).signal
        assert sig.stop_price == 103.0 and sig.target_price == 94.0

    def test_merge_target_on_wrong_side_falls_back_to_primary(self):
        # nearest target (99) is below entry for a LONG -> use primary's target
        agg = SignalAggregator(0.1, {"a": 1.0, "b": 0.1})
        s1 = make_signal(strategy="a", confidence=0.9, stop=95.0, target=110.0)
        s2 = make_signal(strategy="b", confidence=0.9, entry=90.0, stop=85.0, target=99.0)
        sig = agg.aggregate(_ctx(), [s1, s2]).signal
        assert sig.target_price == 110.0

    def test_single_signal_returned_unmerged(self):
        agg = SignalAggregator(0.1, {"a": 1.0})
        s = make_signal(strategy="a", confidence=0.8)
        out = agg.aggregate(_ctx(), [s])
        assert out.signal is s and not out.is_confluent


class TestRegimeFit:
    def test_crisis_unconditionally_zero_even_if_declared(self):
        s = make_signal(strategy="a")
        assert regime_fit_multiplier([s], Regime.CRISIS, {"a": {Regime.CRISIS}}) == 0.0

    @pytest.mark.parametrize("r", [Regime.TREND, Regime.RANGE])
    def test_calm_regimes_unclipped(self, r):
        assert regime_fit_multiplier([make_signal()], r) == 1.0

    def test_high_vol_clips_unless_all_declare(self):
        a, b = make_signal(strategy="a"), make_signal(strategy="b")
        decl = {"a": {Regime.HIGH_VOL}, "b": {Regime.HIGH_VOL}}
        assert regime_fit_multiplier([a, b], Regime.HIGH_VOL, decl) == 1.0
        assert regime_fit_multiplier([a, b], Regime.HIGH_VOL, {"a": {Regime.HIGH_VOL}}) == 0.7
        assert regime_fit_multiplier([a], Regime.HIGH_VOL, None) == 0.7
        assert regime_fit_multiplier([], Regime.HIGH_VOL, decl) == 0.7


class TestLiquidity:
    def test_no_info_is_neutral(self):
        assert liquidity_multiplier(_ctx()) == 1.0

    def test_spread_linear_penalty_and_cutoff(self):
        assert liquidity_multiplier(_ctx(extras={"spread_ratio": 1.0})) == 1.0
        assert liquidity_multiplier(_ctx(extras={"spread_ratio": 2.0})) == pytest.approx(0.7)
        assert liquidity_multiplier(_ctx(extras={"spread_ratio": 3.0})) == 0.0
        assert (
            liquidity_multiplier(_ctx(extras={"spread_ratio": 2.0}), max_spread_multiple=2.0) == 0.0
        )

    def test_spread_below_one_not_a_bonus(self):
        assert liquidity_multiplier(_ctx(extras={"spread_ratio": 0.5})) == 1.0

    def test_low_relative_volume_penalty(self):
        assert liquidity_multiplier(_ctx(rel_volume=0.4)) == pytest.approx(0.6)
        assert liquidity_multiplier(_ctx(rel_volume=0.5)) == 1.0

    def test_combined(self):
        c = _ctx(extras={"spread_ratio": 2.0}, rel_volume=0.1)
        assert liquidity_multiplier(c) == pytest.approx(0.42)


class TestMute:
    def test_total_vs_partial_and_str(self, caplog):
        agg = SignalAggregator(0.5, {"weak": 0.4, "drift": 1.0}, {"drift": {Regime.HIGH_VOL}})
        v = agg.structurally_mute({"weak": 1.0, "drift": 0.6, "ok": 1.0})
        assert set(v) == {"weak", "ok"}  # unknown weight -> 0 -> silent everywhere
        assert v["weak"].is_total and "her rejimde sessiz" in str(v["weak"])
        # drift declares HIGH_VOL -> unclipped there; TREND/RANGE are 1.0: not silent.
        assert "drift" not in v
        with caplog.at_level(logging.CRITICAL):
            agg.assert_no_mute_strategies({"weak": 1.0})
        assert any("YAPISAL" in r.message for r in caplog.records)

    def test_partial_mute_reported_separately(self, caplog):
        agg = SignalAggregator(0.5, {"d": 1.0})  # no declaration: HIGH_VOL clipped to 0.7
        v = agg.structurally_mute({"d": 0.6})["d"]
        assert not v.is_total and [r.value for r in v.silent_regimes] == ["high_vol"]
        assert v.worst_reachable == pytest.approx(0.42) and v.best_reachable == pytest.approx(0.6)
        assert isinstance(v, MuteVerdict) and "high_vol" in str(v)
        with caplog.at_level(logging.CRITICAL):
            agg.assert_no_mute_strategies({"d": 0.6})
        assert any("REJIME BAGLI" in r.message for r in caplog.records)

    def test_no_verdicts_is_silent(self, caplog):
        agg = SignalAggregator(0.5, {"a": 1.0})
        with caplog.at_level(logging.CRITICAL):
            agg.assert_no_mute_strategies({"a": 0.9})
        assert not caplog.records


# ------------------------------------------------------------------ regime


class TestRegimeDetection:
    def test_vix_threshold_strict(self):
        assert detect_regime(15, 0.5, vix=30.0).regime is not Regime.CRISIS
        r = detect_regime(15, 0.5, vix=30.01)
        assert r.regime is Regime.CRISIS and r.blocks_new_positions and "VIX" in r.reasons[0]

    def test_index_return_threshold_inclusive(self):
        assert detect_regime(15, 0.5, index_daily_return=-0.0299).regime is not Regime.CRISIS
        assert detect_regime(15, 0.5, index_daily_return=-0.03).regime is Regime.CRISIS

    def test_crisis_beats_high_vol_and_trend(self):
        assert detect_regime(40, 0.99, True, vix=45).regime is Regime.CRISIS

    def test_missing_vix_falls_back_to_index(self):
        assert detect_regime(40, 0.1, vix=None, index_daily_return=-0.05).regime is Regime.CRISIS

    def test_high_vol_before_trend_and_strict(self):
        assert detect_regime(40, 0.80, True).regime is Regime.TREND
        r = detect_regime(40, 0.81, True)
        assert r.regime is Regime.HIGH_VOL and r.size_multiplier == 0.5

    def test_trend_requires_alignment_when_known(self):
        assert detect_regime(25.0, 0.5, True).regime is Regime.RANGE  # ADX not > 25
        assert detect_regime(26, 0.5, True).regime is Regime.TREND
        assert detect_regime(26, 0.5, None).regime is Regime.TREND
        r = detect_regime(26, 0.5, False)
        assert r.regime is Regime.RANGE and any("EMA sirali degil" in x for x in r.reasons)

    def test_range_and_middle_zone_and_none(self):
        r = detect_regime(19.9, 0.5, bb_width=0.0123)
        assert r.regime is Regime.RANGE and any("BB" in x for x in r.reasons)
        assert detect_regime(22, 0.5).reasons == ["ADX ara bolgede (20-25), net trend yok"]
        assert detect_regime(None, None).regime is Regime.RANGE

    def test_size_multiplier_table(self):
        def mk(r):
            return RegimeState(r, None, None, None, None, [])

        assert [
            mk(r).size_multiplier
            for r in (Regime.TREND, Regime.RANGE, Regime.HIGH_VOL, Regime.CRISIS)
        ] == [
            1.0,
            1.0,
            0.5,
            0.0,
        ]


def test_ema_aligned():
    assert ema_aligned(3, 2, 1) is True and ema_aligned(1, 2, 3) is True
    assert ema_aligned(3, 1, 2) is False
    assert ema_aligned(None, 2, 1) is None
    assert ema_aligned(float("nan"), 2, 1) is None


def test_regime_series_maps_rows_and_handles_short_aux_series():
    df = pd.DataFrame(
        {
            "adx": [30.0, 10.0, float("nan"), 30.0],
            "atr_percentile": [0.5, 0.5, 0.5, 0.9],
            "ema_9": [3, 1, 1, 3],
            "ema_21": [2, 1, 1, 2],
            "ema_50": [1, 1, 1, 1],
        },
        index=pd.date_range("2026-01-01", periods=4),
    )
    vix = pd.Series([12.0, 12.0, 40.0])  # shorter than frame -> last row has no vix
    out = regime_series(df, vix=vix)
    assert list(out) == ["trend", "range", "crisis", "high_vol"]
    assert out.name == "regime" and out.index.equals(df.index)
    idx = pd.Series([0, 0, 0, -0.04])
    assert regime_series(df, index_returns=idx).iloc[3] == "crisis"


# ------------------------------------------------------------- state store


def _state(**kw) -> PaperEngineState:
    s = PaperEngineState(equity=2000.0, peak_equity=2100.0)
    for k, v in kw.items():
        setattr(s, k, v)
    return s


class TestStateStore:
    def test_default_path_override_and_fallback(self, monkeypatch):
        monkeypatch.setenv("RUKI_RISK_STATE", "/x/y.json")
        assert str(default_path()) == "/x/y.json"
        monkeypatch.delenv("RUKI_RISK_STATE")
        assert default_path().parts[-2:] == ("data", "risk_state.json")

    def test_missing_file_is_none(self, tmp_path):
        assert RiskStateStore(tmp_path / "nope.json").load() is None

    def test_roundtrip_keys_and_no_tmp_left(self, tmp_path):
        st = _state(realized_pnl_today=-5.5, realized_pnl_week=-12.0, trades_this_week=3)
        st.roll_counters(datetime(2026, 3, 3, 16, 0, tzinfo=UTC))
        store = RiskStateStore(tmp_path / "d" / "s.json")
        store.save(st, last_rebase_at="2026-03-03")
        got = store.load()
        assert got["day_key"].isoformat() == "2026-03-03"
        assert got["week_key"] == (2026, 10)
        assert got["equity"] == 2000.0 and got["trades_this_week"] == 3
        assert got["last_rebase_at"] == "2026-03-03"
        assert [p.name for p in (tmp_path / "d").iterdir()] == ["s.json"]

    def test_unset_keys_saved_as_none(self, tmp_path):
        store = RiskStateStore(tmp_path / "s.json")
        store.save(_state())
        got = store.load()
        assert got["day_key"] is None and got["week_key"] is None and got["last_rebase_at"] is None

    def test_save_failure_leaves_no_tmp_and_keeps_old(self, tmp_path, monkeypatch):
        store = RiskStateStore(tmp_path / "s.json")
        store.save(_state())
        before = (tmp_path / "s.json").read_text()

        def boom(*_a, **_k):
            raise OSError("disk full")

        monkeypatch.setattr("src.risk.state_store.os.replace", boom)
        with pytest.raises(OSError):
            store.save(_state(equity=1.0))
        assert (tmp_path / "s.json").read_text() == before
        assert [p.name for p in tmp_path.iterdir()] == ["s.json"]

    @pytest.mark.parametrize(
        "mutate",
        [
            lambda d: d.update(equity=0),
            lambda d: d.update(equity=True),
            lambda d: d.update(equity="2000"),
            lambda d: d.update(equity=float("nan")),
            lambda d: d.update(peak_equity=1.0),
            lambda d: d.update(trades_this_week=-1),
            lambda d: d.update(trades_this_week=1.5),
            lambda d: d.update(trades_this_week=True),
            lambda d: d.update(day_key="not-a-date"),
            lambda d: d.pop("realized_pnl_week"),
            lambda d: d.update(week_key=["x", 1]),
        ],
    )
    def test_invalid_content_raises(self, tmp_path, mutate):
        store = RiskStateStore(tmp_path / "s.json")
        store.save(_state())
        data = json.loads(store.path.read_text())
        mutate(data)
        store.path.write_text(json.dumps(data))
        with pytest.raises(RiskStateError):
            store.load()

    @pytest.mark.parametrize("raw", ["", "{trunc", "[]", "null", "42"])
    def test_corrupt_file_raises_never_invents_numbers(self, tmp_path, raw):
        p = tmp_path / "s.json"
        p.write_text(raw)
        with pytest.raises(RiskStateError):
            RiskStateStore(p).load()

    def test_unreadable_path_raises(self, tmp_path):
        d = tmp_path / "dir.json"
        d.mkdir()
        with pytest.raises(RiskStateError, match="okunamadi"):
            RiskStateStore(d).load()

    def test_malformed_week_key_length_becomes_none_and_bad_rebase_ignored(self, tmp_path):
        store = RiskStateStore(tmp_path / "s.json")
        store.save(_state())
        data = json.loads(store.path.read_text())
        data.update(week_key=[2026], last_rebase_at=5)
        store.path.write_text(json.dumps(data))
        got = store.load()
        assert got["week_key"] is None and got["last_rebase_at"] is None

    def test_equity_tolerance_on_peak(self, tmp_path):
        store = RiskStateStore(tmp_path / "s.json")
        store.save(_state(equity=2000.0, peak_equity=2000.0 - 1e-10))
        assert store.load()["equity"] == 2000.0


class TestRolloverAfterRestore:
    """ET day / ISO week keys drive counter resets after a restart."""

    def _restore(self, tmp_path, at_save: datetime) -> PaperEngineState:
        st = _state(realized_pnl_today=-40.0, realized_pnl_week=-90.0, trades_this_week=4)
        st.roll_counters(at_save)
        store = RiskStateStore(tmp_path / "s.json")
        store.save(st)
        d = store.load()
        new = PaperEngineState(equity=d["equity"], peak_equity=d["peak_equity"])
        new.realized_pnl_today = d["realized_pnl_today"]
        new.realized_pnl_week = d["realized_pnl_week"]
        new.trades_this_week = d["trades_this_week"]
        new._day_key, new._week_key = d["day_key"], d["week_key"]
        return new

    def test_same_et_day_keeps_counters(self, tmp_path):
        new = self._restore(tmp_path, datetime(2026, 3, 3, 16, 0, tzinfo=UTC))
        new.roll_counters(datetime(2026, 3, 3, 20, 0, tzinfo=UTC))
        assert new.realized_pnl_today == -40.0 and new.trades_this_week == 4

    def test_et_midnight_not_utc_midnight(self, tmp_path):
        # 03:30 UTC Wed Mar 4 is still Tue Mar 3 23:30 ET -> same day.
        new = self._restore(tmp_path, datetime(2026, 3, 3, 16, 0, tzinfo=UTC))
        new.roll_counters(datetime(2026, 3, 4, 3, 30, tzinfo=UTC))
        assert new.realized_pnl_today == -40.0
        new.roll_counters(datetime(2026, 3, 4, 5, 30, tzinfo=UTC))  # 00:30 ET Wed
        assert new.realized_pnl_today == 0.0 and new.realized_pnl_week == -90.0

    def test_iso_week_rollover_resets_week_counters(self, tmp_path):
        new = self._restore(tmp_path, datetime(2026, 3, 6, 16, 0, tzinfo=UTC))  # Fri
        new.roll_counters(datetime(2026, 3, 9, 15, 0, tzinfo=UTC))  # Mon
        assert new.realized_pnl_week == 0.0 and new.trades_this_week == 0
        assert new._week_key == (2026, 11)

    def test_sunday_et_evening_is_still_old_week(self, tmp_path):
        new = self._restore(tmp_path, datetime(2026, 3, 6, 16, 0, tzinfo=UTC))
        new.roll_counters(datetime(2026, 3, 9, 3, 0, tzinfo=UTC))  # Sun 22:00 ET (EDT from Mar 8)
        assert new.trades_this_week == 4

    def test_year_boundary_iso_week(self, tmp_path):
        new = self._restore(tmp_path, datetime(2025, 12, 26, 16, 0, tzinfo=UTC))
        new.roll_counters(datetime(2025, 12, 30, 16, 0, tzinfo=UTC))  # ISO 2026-W01
        assert new._week_key == (2026, 1) and new.trades_this_week == 0

    def test_clock_going_backwards_does_not_reset(self, tmp_path):
        new = self._restore(tmp_path, datetime(2026, 3, 5, 16, 0, tzinfo=UTC))
        new.roll_counters(datetime(2026, 3, 2, 16, 0, tzinfo=UTC))
        assert new.realized_pnl_today == -40.0 and new.trades_this_week == 4
        assert new._day_key.isoformat() == "2026-03-05"
