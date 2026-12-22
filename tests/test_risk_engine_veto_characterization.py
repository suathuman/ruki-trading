"""Characterization tests: every veto path of src/risk/engine.py.

Complements tests/test_risk_engine.py (properties + a few examples). Here:
gate order, exact inclusive/exclusive limits, and degenerate/missing input.

Config (paper): risk 1%/trade, daily 2%, weekly 4%, drawdown 10%,
3 concurrent, margin 40%, 2 per sector, 8 trades/week, corr 0.85.
Equity 2000 -> limits 20 / 40 / 80 / 200 USD.
"""

from __future__ import annotations

import math
from datetime import timedelta

import pandas as pd
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from src.config.schema import Regime
from src.core.types import Direction
from src.data.calendar import MarketCalendar
from src.features.relative import CorrelationSnapshot
from src.risk.blackout import BlackoutChecker
from src.risk.engine import RejectCode, RiskDecision, RiskEngine, Verdict
from src.risk.killswitch import KillSwitch
from src.risk.limits import OpenPosition, PortfolioState
from tests.conftest import MID_SESSION, make_signal

NAN = float("nan")


@pytest.fixture(scope="module")
def _cal() -> MarketCalendar:
    return MarketCalendar("NYSE")


@pytest.fixture
def eng(config, _cal) -> RiskEngine:
    _cal.clear_events()
    return RiskEngine(config, BlackoutChecker(config.blackouts, _cal), KillSwitch())


def state(equity=2000.0, peak=None, positions=(), **kw) -> PortfolioState:
    return PortfolioState(
        equity=equity, peak_equity=equity if peak is None else peak, positions=list(positions),
        as_of=MID_SESSION, **kw,
    )  # fmt: skip


def pos(ticker, size=1.0, entry=100.0, stop=99.0, sector="s", margin_rate=0.20) -> OpenPosition:
    return OpenPosition(ticker, Direction.LONG, size, entry, stop, sector, MID_SESSION, margin_rate)


def ev(eng, calibration, sig=None, st_=None, **kw) -> RiskDecision:
    kw.setdefault("sector", "tech")
    kw.setdefault("margin_rate", 0.20)
    return eng.evaluate(sig or make_signal(), st_ or state(), calibration, **kw)


def corr(a, b, c) -> CorrelationSnapshot:
    m = pd.DataFrame([[1.0, c], [c, 1.0]], index=[a, b], columns=[a, b])
    return CorrelationSnapshot([a, b], m, 60)


# ---------------------------------------------------------------------------
# RiskDecision plumbing
# ---------------------------------------------------------------------------


class TestDecisionObject:
    def test_reject_factory_and_str(self):
        d = RiskDecision.reject(RejectCode.REGIME, "why")
        assert not d.approved and d.verdict is Verdict.REJECT
        assert d.primary_reason == "why" and str(d) == "RED [regime]: why"

    def test_reject_without_code_renders_question_mark(self):
        d = RiskDecision(verdict=Verdict.REJECT)
        assert str(d) == "RED [?]: " and d.primary_reason == ""

    def test_default_verdict_must_be_explicit_and_approved_means_approve(self):
        assert RiskDecision(verdict=Verdict.APPROVE).approved

    def test_approve_str_mentions_size(self, eng, locked_calibration):
        d = ev(eng, locked_calibration)
        assert d.approved and str(d).startswith("ONAY: ")

    def test_decision_is_frozen(self):
        d = RiskDecision.reject(RejectCode.PAUSED, "x")
        with pytest.raises(AttributeError):
            d.verdict = Verdict.APPROVE  # type: ignore[misc]

    def test_every_reject_has_code_and_reason(self, eng, locked_calibration):
        eng.kill.pause()
        d = ev(eng, locked_calibration)
        assert d.reject_code is RejectCode.PAUSED and d.reasons and d.size is None


# ---------------------------------------------------------------------------
# Gate 0: kill switch / pause, and gate ORDER
# ---------------------------------------------------------------------------


class TestGateZeroAndOrdering:
    def test_kill_switch_beats_everything(self, eng, locked_calibration):
        eng.kill.manual()
        bad = state(equity=2000, peak=2000, realized_pnl_today=-999)  # also an account breach
        d = ev(eng, locked_calibration, st_=bad, regime_multiplier=0.0, is_halted=True)
        assert d.reject_code is RejectCode.KILLSWITCH and "kill switch" in d.primary_reason

    def test_pause_beats_account_limit(self, eng, locked_calibration):
        eng.kill.pause()
        d = ev(eng, locked_calibration, st_=state(realized_pnl_today=-999))
        assert d.reject_code is RejectCode.PAUSED

    def test_account_limit_beats_blackout(self, eng, locked_calibration):
        d = ev(eng, locked_calibration, st_=state(realized_pnl_today=-40.0), is_halted=True)
        assert d.reject_code is RejectCode.ACCOUNT_LIMIT

    def test_blackout_beats_regime(self, eng, locked_calibration):
        d = ev(eng, locked_calibration, is_halted=True, regime_multiplier=0.0)
        assert d.reject_code is RejectCode.BLACKOUT

    def test_regime_beats_leverage_and_size(self, eng, locked_calibration):
        eng.leverage.ladder.decrease(0.0)
        d = ev(eng, locked_calibration, regime_multiplier=0.0, min_deal_size=1e9)
        assert d.reject_code is RejectCode.REGIME

    def test_leverage_block_beats_size(self, eng, locked_calibration):
        eng.leverage.ladder.decrease(0.0)
        d = ev(eng, locked_calibration, min_deal_size=1e9)
        assert d.reject_code is RejectCode.LEVERAGE_BLOCKED

    def test_size_beats_position_limits(self, eng, locked_calibration):
        crowded = state(
            positions=[pos("A", sector="a"), pos("B", sector="b"), pos("C", sector="c")]
        )
        d = ev(eng, locked_calibration, st_=crowded, min_deal_size=1e9)
        assert d.reject_code is RejectCode.SIZE_NOT_VIABLE


# ---------------------------------------------------------------------------
# Gate 1: account limits, exact boundaries (equity 2000)
# ---------------------------------------------------------------------------


class TestAccountLimitBoundaries:
    @pytest.mark.parametrize(
        "kw, rejected",
        [
            (dict(realized_pnl_today=-39.99), False),
            (dict(realized_pnl_today=-40.0), True),  # >= : inclusive
            (dict(realized_pnl_today=40.0), False),  # profit never blocks
            (dict(realized_pnl_week=-79.99), False),
            (dict(realized_pnl_week=-80.0), True),
            (dict(trades_this_week=7), False),
            (dict(trades_this_week=8), True),
        ],
    )
    def test_inclusive_limits(self, eng, locked_calibration, kw, rejected):
        d = ev(eng, locked_calibration, st_=state(**kw))
        assert (d.reject_code is RejectCode.ACCOUNT_LIMIT) is rejected
        if not rejected:
            assert d.approved

    def test_drawdown_just_under_and_at_limit(self, eng, locked_calibration):
        # peak 2000: equity 1800.01 -> 9.9995 % ; 1800 -> exactly 10 %
        assert ev(
            eng, locked_calibration, st_=state(equity=1800.01, peak=2000.0)
        ).reject_code is not (RejectCode.ACCOUNT_LIMIT)
        d = ev(eng, locked_calibration, st_=state(equity=1800.0, peak=2000.0))
        assert d.reject_code is RejectCode.ACCOUNT_LIMIT
        assert [b.name for b in d.breaches] == ["max_drawdown"]

    def test_multiple_breaches_all_reported(self, eng, locked_calibration):
        d = ev(
            eng,
            locked_calibration,
            st_=state(realized_pnl_today=-50, realized_pnl_week=-90, trades_this_week=9),
        )
        assert {b.name for b in d.breaches} == {
            "max_daily_loss",
            "max_weekly_loss",
            "max_trades_per_week",
        }
        assert len(d.reasons) == 3 and d.size is None

    def test_limits_scale_with_equity(self, eng, locked_calibration):
        # equity 1000 -> daily limit 20
        assert ev(
            eng, locked_calibration, st_=state(equity=1000.0, realized_pnl_today=-19.99)
        ).approved
        assert ev(
            eng, locked_calibration, st_=state(equity=1000.0, realized_pnl_today=-20.0)
        ).reject_code is (RejectCode.ACCOUNT_LIMIT)

    def test_check_account_health_triggers_kill_only_for_drawdown(self, eng):
        assert [b.name for b in eng.check_account_health(state(realized_pnl_today=-40.0))] == [
            "max_daily_loss"
        ]
        assert not eng.kill.is_engaged
        breaches = eng.check_account_health(state(equity=1800.0, peak=2000.0))
        assert [b.name for b in breaches] == ["max_drawdown"] and eng.kill.is_engaged

    def test_check_account_health_does_not_retrigger(self, eng):
        s = state(equity=1700.0, peak=2000.0)
        eng.check_account_health(s)
        first = eng.kill.event
        eng.check_account_health(s)
        assert eng.kill.event is first

    def test_check_account_health_clean(self, eng):
        assert eng.check_account_health(state()) == [] and not eng.kill.is_engaged


# ---------------------------------------------------------------------------
# Gate 2/3/4/5
# ---------------------------------------------------------------------------


class TestBlackoutRegimeLeverageSize:
    def test_blackout_carries_reasons_and_blackout_objects(self, eng, locked_calibration):
        d = ev(eng, locked_calibration, is_halted=True, spread_ratio=99.0)
        assert d.reject_code is RejectCode.BLACKOUT
        assert [b.code for b in d.blackouts] == ["symbol_halted", "wide_spread"]
        assert d.reasons == [b.message for b in d.blackouts]

    def test_closed_market_via_at_override(self, eng, locked_calibration):
        sunday = MID_SESSION - timedelta(days=2)  # 2026-03-01 Sunday
        d = ev(eng, locked_calibration, at=sunday)
        assert d.reject_code is RejectCode.BLACKOUT and d.blackouts[0].code == "market_closed"

    def test_at_defaults_to_signal_ts(self, eng, locked_calibration):
        sunday = MID_SESSION - timedelta(days=2)
        d = ev(eng, locked_calibration, sig=make_signal(ts=sunday))
        assert d.reject_code is RejectCode.BLACKOUT

    def test_staleness_thresholds_come_from_config(self, eng, locked_calibration, config):
        ok = config.data.max_quote_age_seconds
        assert ev(eng, locked_calibration, data_age_seconds=ok).approved
        assert (
            ev(eng, locked_calibration, data_age_seconds=ok + 0.1).reject_code
            is RejectCode.BLACKOUT
        )
        f = config.data.max_staleness_seconds
        assert ev(eng, locked_calibration, feed_silence_seconds=f).approved
        assert (
            ev(eng, locked_calibration, feed_silence_seconds=f + 0.1).reject_code
            is RejectCode.BLACKOUT
        )

    def test_spread_threshold_from_config(self, eng, locked_calibration, config):
        m = config.data.max_spread_multiple
        assert ev(eng, locked_calibration, spread_ratio=m).approved
        assert ev(eng, locked_calibration, spread_ratio=m + 0.01).reject_code is RejectCode.BLACKOUT

    @pytest.mark.parametrize(
        "mult, code",
        [(0.0, RejectCode.REGIME), (-0.5, RejectCode.REGIME), (-1e-12, RejectCode.REGIME)],
    )
    def test_regime_multiplier_non_positive_rejected(self, eng, locked_calibration, mult, code):
        d = ev(
            eng, locked_calibration, sig=make_signal(regime=Regime.CRISIS), regime_multiplier=mult
        )
        assert d.reject_code is code and "crisis" in d.primary_reason

    def test_tiny_positive_regime_multiplier_is_not_a_regime_veto_and_yields_dust(
        self, eng, locked_calibration
    ):
        # Characterization: with unknown lot constraints (min_deal_size=0, the orchestrator's
        # default for unmapped tickers) a ~1e-7-share position is APPROVED.
        d = ev(eng, locked_calibration, regime_multiplier=1e-9)
        assert d.approved and 0 < d.size.size < 1e-5
        viable = ev(eng, locked_calibration, regime_multiplier=1e-9, min_deal_size=0.01)
        assert viable.reject_code is RejectCode.SIZE_NOT_VIABLE

    def test_regime_multiplier_scales_size_down(self, eng, locked_calibration):
        full = ev(eng, locked_calibration).size.size
        half = ev(eng, locked_calibration, regime_multiplier=0.5).size.size
        assert half == pytest.approx(full / 2, rel=1e-3)

    def test_leverage_blocked_decision_has_leverage_but_no_size(self, eng, locked_calibration):
        eng.leverage.ladder.decrease(0.0)
        d = ev(eng, locked_calibration)
        assert d.reject_code is RejectCode.LEVERAGE_BLOCKED
        assert d.leverage is not None and d.leverage.is_blocked and d.size is None
        assert "kaldirac merdiveni" in d.primary_reason

    def test_size_not_viable_min_lot(self, eng, locked_calibration):
        d = ev(eng, locked_calibration, min_deal_size=100.0)
        assert (
            d.reject_code is RejectCode.SIZE_NOT_VIABLE
            and d.size is not None
            and not d.size.is_viable
        )

    def test_unknown_margin_rate_uses_conservative_default(self, eng, locked_calibration, config):
        d_none = ev(eng, locked_calibration, margin_rate=None)
        d_default = ev(eng, locked_calibration, margin_rate=config.risk.default_margin_rate)
        assert d_none.approved and d_none.size.size == d_default.size.size


# ---------------------------------------------------------------------------
# Gate 6/7: position limits and margin
# ---------------------------------------------------------------------------


class TestPositionAndMargin:
    def test_concurrent_positions_limit_is_inclusive(self, eng, locked_calibration):
        two = state(positions=[pos("A", sector="a"), pos("B", sector="b")])
        assert ev(eng, locked_calibration, st_=two).approved
        three = state(positions=[pos("A", sector="a"), pos("B", sector="b"), pos("C", sector="c")])
        d = ev(eng, locked_calibration, st_=three)
        assert d.reject_code is RejectCode.POSITION_LIMIT
        assert [b.name for b in d.breaches] == ["max_concurrent_positions"]

    def test_duplicate_ticker(self, eng, locked_calibration):
        d = ev(eng, locked_calibration, st_=state(positions=[pos("AAPL", sector="x")]))
        assert d.reject_code is RejectCode.POSITION_LIMIT
        assert [b.name for b in d.breaches] == ["duplicate_position"]

    def test_sector_limit_inclusive_and_none_sector_exempt(self, eng, locked_calibration):
        one = state(positions=[pos("A", sector="tech")])
        assert ev(eng, locked_calibration, st_=one).approved
        two = state(positions=[pos("A", sector="tech"), pos("B", sector="tech")])
        d = ev(eng, locked_calibration, st_=two)
        assert [b.name for b in d.breaches] == ["max_positions_per_sector"]
        assert ev(eng, locked_calibration, st_=two, sector=None).approved

    def test_existing_notional_clips_size_to_leverage_cap(self, eng, locked_calibration):
        # 1900 notional already on a 2000 account with 1.0x cap: little room left.
        s = state(
            positions=[pos("A", size=19, entry=100.0, stop=99.0, sector="a", margin_rate=0.05)]
        )
        d = ev(eng, locked_calibration, st_=s)
        if d.approved:
            assert d.size.notional_account <= 2000 * 1.0 - 1900 + 1e-6
        else:
            assert d.reject_code in {
                RejectCode.SIZE_NOT_VIABLE,
                RejectCode.POSITION_LIMIT,
                RejectCode.MARGIN,
            }

    def test_broker_available_margin_veto(self, eng, locked_calibration):
        d = ev(eng, locked_calibration, st_=state(available_margin=0.0))
        assert d.reject_code is RejectCode.MARGIN and d.margin is not None and not d.margin.is_ok
        assert d.size is not None  # size computed before margin gate

    def test_ample_available_margin_passes(self, eng, locked_calibration):
        assert ev(eng, locked_calibration, st_=state(available_margin=2000.0)).approved

    def test_margin_buffer_full_is_size_not_viable_not_margin(self, eng, locked_calibration):
        s = state(
            positions=[pos("A", size=10, entry=100.0, stop=99.0, sector="a", margin_rate=0.90)]
        )
        d = ev(eng, locked_calibration, st_=s)
        assert d.reject_code is RejectCode.SIZE_NOT_VIABLE and "marj" in d.primary_reason


# ---------------------------------------------------------------------------
# Gate 8: correlation, Gate 9: stop cascade
# ---------------------------------------------------------------------------


class TestCorrelationGate:
    def test_exact_limit_allowed_just_above_rejected(self, eng, locked_calibration):
        s = state(positions=[pos("MSFT", sector="m")])
        ok = ev(eng, locked_calibration, st_=s, correlations=corr("AAPL", "MSFT", 0.85))
        assert ok.approved and ok.context["max_pairwise_correlation"] == 0.85
        bad = ev(eng, locked_calibration, st_=s, correlations=corr("AAPL", "MSFT", 0.8500001))
        assert bad.reject_code is RejectCode.CORRELATION and "korele" in bad.primary_reason

    def test_effective_leverage_gate_after_penalty(self, eng, locked_calibration):
        # corr 0.8 (< 0.85) but 1000 + 571 notional x 1.4 penalty = 1.10x > 1.0x cap.
        s = state(positions=[pos("MSFT", size=10, entry=100.0, stop=99.0, sector="m")])
        d = ev(eng, locked_calibration, st_=s, correlations=corr("AAPL", "MSFT", 0.8))
        assert d.reject_code is RejectCode.CORRELATION
        assert "efektif kaldirac" in d.primary_reason
        assert d.context["effective_leverage"] == pytest.approx(1.1, abs=1e-3)
        assert d.context["avg_pairwise_correlation"] == 0.8

    def test_effective_leverage_within_cap_approves_and_reports_context(
        self, eng, locked_calibration
    ):
        s = state(positions=[pos("MSFT", size=5, entry=100.0, stop=99.0, sector="m")])
        d = ev(eng, locked_calibration, st_=s, correlations=corr("AAPL", "MSFT", 0.8))
        assert d.approved and d.context["effective_leverage"] == pytest.approx(0.75, abs=1e-3)

    def test_negative_correlation_gives_no_penalty(self, eng, locked_calibration):
        s = state(positions=[pos("MSFT", size=10, entry=100.0, stop=99.0, sector="m")])
        d = ev(eng, locked_calibration, st_=s, correlations=corr("AAPL", "MSFT", -0.9))
        assert d.approved and d.context["effective_leverage"] == pytest.approx(0.7857, abs=1e-3)

    def test_unrelated_snapshot_ticker_is_zero_correlation(self, eng, locked_calibration):
        s = state(positions=[pos("XOM", sector="x")])
        d = ev(eng, locked_calibration, st_=s, correlations=corr("AAPL", "MSFT", 0.99))
        assert d.approved and d.context["max_pairwise_correlation"] == 0.0

    def test_gate_skipped_without_positions(self, eng, locked_calibration):
        d = ev(eng, locked_calibration, correlations=corr("AAPL", "MSFT", 0.99))
        assert d.approved and "max_pairwise_correlation" not in d.context

    def test_gate_skipped_when_snapshot_missing(self, eng, locked_calibration):
        s = state(positions=[pos("MSFT", sector="m")])
        d = ev(eng, locked_calibration, st_=s, correlations=None)
        assert d.approved and "max_pairwise_correlation" not in d.context

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "BUG: src/risk/engine.py:313 `if correlations is not None and state.positions` silently "
            "skips gate 8 when no snapshot is supplied, contradicting the module docstring "
            "(l.20-21: uncomputable correlation is conservative -> reject). LIVE DEFECT AT THE CALL "
            "SITE: src/orchestrator.py:1069-1086 and src/backtest/engine.py:344-353 never pass "
            "`correlations` (nor is_halted / spread_ratio; no other src module supplies them), so "
            "on the live path the correlation gate and the symbol-halt / wide-spread blackouts "
            "are dead code."
        ),
    )
    def test_missing_snapshot_with_open_positions_should_not_approve(self, eng, locked_calibration):
        s = state(positions=[pos("MSFT", sector="m")])
        assert not ev(eng, locked_calibration, st_=s, correlations=None).approved


class TestStopCascade:
    @pytest.mark.parametrize(
        "existing_risk, rejected",
        [
            (170.0, False),
            (180.0, False),
            (181.0, True),
        ],  # + new 20 USD risk -> 190 / 200 / 201 vs 200
    )
    def test_cascade_limit_strictly_greater(self, eng, locked_calibration, existing_risk, rejected):
        s = state(
            positions=[pos("MSFT", size=1, entry=100.0, stop=100.0 - existing_risk, sector="m")]
        )
        d = ev(eng, locked_calibration, st_=s)
        assert (d.reject_code is RejectCode.STOP_CASCADE) is rejected
        if rejected:
            assert d.context["total_risk_usd"] == pytest.approx(201.0)
            assert d.context["cascade_drawdown_pct"] == pytest.approx(0.1005, abs=1e-4)
        else:
            assert d.approved

    def test_cascade_accounts_for_prior_drawdown(self, eng, locked_calibration):
        # peak 2100, equity 2000 -> already 4.76 % down (ladder halves the size to 10 USD risk).
        ok = ev(eng, locked_calibration, st_=state(equity=2000.0, peak=2100.0))
        assert ok.approved and ok.size.risk_account == pytest.approx(10.0, abs=0.01)
        held = [pos("M", stop=1.0, sector="m")]  # 99 USD at risk
        edge = ev(eng, locked_calibration, st_=state(equity=2000.0, peak=2100.0, positions=held))
        assert edge.approved and edge.context["cascade_drawdown_pct"] == pytest.approx(
            0.0995, abs=1e-4
        )
        d = ev(eng, locked_calibration, st_=state(equity=2000.0, peak=2150.0, positions=held))
        assert d.reject_code is RejectCode.STOP_CASCADE
        assert d.context["cascade_drawdown_pct"] == pytest.approx(0.1181, abs=1e-4)

    def test_ladder_zero_rung_blocks_before_the_10pct_account_limit(self, eng, locked_calibration):
        # dd 9.09 % is still below max_drawdown_pct (10 %) but above the 8 % rung -> mult 0.
        d = ev(eng, locked_calibration, st_=state(equity=2000.0, peak=2200.0))
        assert d.reject_code is RejectCode.LEVERAGE_BLOCKED
        assert d.leverage.drawdown_multiplier == 0.0

    def test_cascade_reject_carries_size_leverage_margin(self, eng, locked_calibration):
        s = state(
            positions=[pos("MSFT", stop=1.0, sector="m"), pos("XOM", stop=1.0, sector="x")]
        )  # 99 + 99 at risk
        d = ev(eng, locked_calibration, st_=s)
        assert d.reject_code is RejectCode.STOP_CASCADE
        assert d.size is not None and d.leverage is not None and d.margin is not None


class TestApprovalContext:
    def test_approved_context_and_reasons(self, eng, locked_calibration):
        d = ev(eng, locked_calibration)
        assert d.approved and d.reject_code is None
        assert d.context["cascade_drawdown_pct"] == pytest.approx(0.01)
        assert d.context["leverage_size_multiplier"] == 1.0
        assert d.reasons and "kalibrasyon kilitli" in d.reasons[0]
        assert d.size is not None and d.leverage is not None and d.margin is not None
        assert d.breaches == [] and d.blackouts == []

    def test_risk_never_exceeds_one_percent_of_equity(self, eng, locked_calibration):
        for equity in (500.0, 2000.0, 12345.67):
            d = ev(eng, locked_calibration, st_=state(equity=equity))
            if d.approved:
                assert d.size.risk_account <= equity * 0.01 * (1 + 1e-9)

    def test_short_signal_approved_symmetrically(self, eng, locked_calibration):
        d = ev(eng, locked_calibration, sig=make_signal(direction=Direction.SHORT))
        assert d.approved and d.size.risk_account == pytest.approx(20.0, abs=0.01)


# ---------------------------------------------------------------------------
# Never approve with missing / degenerate inputs
# ---------------------------------------------------------------------------


class TestDegenerateInputs:
    @pytest.mark.parametrize(
        "equity, peak", [(0.0, 0.0), (0.0, 2000.0), (-5.0, 100.0), (-1e9, 2000.0), (NAN, 2000.0)]
    )
    def test_non_positive_or_nan_equity_never_approves(self, eng, locked_calibration, equity, peak):
        assert not ev(eng, locked_calibration, st_=state(equity=equity, peak=peak)).approved

    @pytest.mark.parametrize("fx", [0.0, -1.0, -1e-12])
    def test_non_positive_fx_rate_rejected(self, eng, locked_calibration, fx):
        d = ev(eng, locked_calibration, fx_rate=fx)
        assert d.reject_code is RejectCode.SIZE_NOT_VIABLE and "kur" in d.primary_reason

    def test_fx_rate_scales_account_values_not_risk(self, eng, locked_calibration):
        base = ev(eng, locked_calibration, fx_rate=1.0)
        chf = ev(eng, locked_calibration, fx_rate=0.8)  # 1 account unit = 0.8 instrument units
        assert chf.approved and chf.size.risk_account == pytest.approx(
            base.size.risk_account, rel=1e-3
        )

    @pytest.mark.parametrize("zero_equity_peak", [0.0, -1.0])
    def test_zero_peak_with_positive_equity_has_no_drawdown_but_cascade_guard(
        self, eng, locked_calibration, zero_equity_peak
    ):
        d = ev(eng, locked_calibration, st_=state(equity=2000.0, peak=zero_equity_peak))
        # peak<=0 -> drawdown 0 and cascade_dd forced to 0.0: documents the fallback.
        assert d.approved and d.context["cascade_drawdown_pct"] == 0.0

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "BUG (defense-in-depth, not live-reachable): NaN peak_equity: limits.py:81 "
            "max(0.0, nan) = 0.0 and `nan > max_drawdown` (engine.py:360) is False, so every "
            "drawdown/cascade gate passes and the engine APPROVES. Persisted risk state cannot "
            "carry NaN (state_store.py:84 rejects non-finite), so this needs a NaN broker equity "
            "feeding the peak tracker."
        ),
    )
    def test_nan_peak_equity_should_not_approve(self, eng, locked_calibration):
        assert not ev(eng, locked_calibration, st_=state(equity=2000.0, peak=NAN)).approved

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "BUG (engine-level missing guard): NaN fx_rate: sizing guards `fx_rate <= 0`, False "
            "for NaN; engine returns ONAY with size nan. fx_bridge.py:68 `quote.rate <= 0` has the "
            "same blind spot and would cache a NaN rate, but on the live path the cost filter "
            "(orchestrator.py:1052, cost/filter.py ratio=nan -> passed=False) rejects it first "
            "(verified), so not exploitable via the orchestrator."
        ),
    )
    def test_nan_fx_rate_should_not_approve(self, eng, locked_calibration):
        d = ev(eng, locked_calibration, fx_rate=NAN)
        assert not d.approved

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "BUG (engine-level missing guard): NaN margin_rate: every margin comparison with NaN "
            "is False, so limits.py max_margin_used, margin_sim and sizing viability all pass; "
            "engine approves with 'marj nan'. The cost filter does not use margin, so nothing "
            "upstream catches it; reachable only if the broker payload yields NaN "
            "(capital_com.py:328 `float(marginFactor)` accepts the string 'nan')."
        ),
    )
    def test_nan_margin_rate_should_not_approve(self, eng, locked_calibration):
        assert not ev(eng, locked_calibration, margin_rate=NAN).approved

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "BUG (engine-level missing guard): src/core/types.py:127 lets Signal(entry_price=nan) be "
            "constructed and the engine then approves it with a NaN size. On the live path the "
            "cost filter rejects it first (verified: ratio nan -> not passed), so not "
            "exploitable via orchestrator.py."
        ),
    )
    def test_nan_entry_signal_should_not_approve(self, eng, locked_calibration):
        sig = make_signal(entry=NAN, stop=95.0, target=110.0)
        assert not ev(eng, locked_calibration, sig=sig).approved

    def test_zero_margin_rate_is_accepted_as_is(self, eng, locked_calibration):
        # Characterization: 0.0 is "known" (not None) -> zero margin, approved.
        d = ev(eng, locked_calibration, margin_rate=0.0)
        assert d.approved and d.size.margin_required_usd == 0.0


PROP = settings(
    max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)


@PROP
@given(
    equity=st.sampled_from([0.0, -1.0, 1.0, 50.0, 2000.0]),
    peak=st.sampled_from([0.0, 1.0, 2000.0, 5000.0]),
    pnl_day=st.sampled_from([0.0, -1.0, -1000.0]),
    fx=st.sampled_from([0.0, -2.0, 0.5, 1.0, 1.5]),
    mult=st.sampled_from([-1.0, 0.0, 0.5, 1.0]),
    margin_rate=st.sampled_from([None, 0.05, 0.2, 1.0]),
)
def test_property_approved_implies_finite_positive_bounded_size(
    eng, locked_calibration, equity, peak, pnl_day, fx, mult, margin_rate
):
    s = state(equity=equity, peak=max(peak, 0.0), realized_pnl_today=pnl_day)
    d = ev(
        eng, locked_calibration, st_=s, fx_rate=fx, regime_multiplier=mult, margin_rate=margin_rate
    )
    if d.approved:
        assert equity > 0 and fx > 0 and mult > 0
        assert d.size is not None and d.size.is_viable and d.size.size > 0
        assert math.isfinite(d.size.size) and math.isfinite(d.size.risk_account)
        assert d.size.risk_account <= equity * 0.01 * (1 + 1e-9)
        assert d.size.notional_account <= equity * eng.leverage.ladder.current_cap * (1 + 1e-9)
    else:
        assert d.reject_code is not None and d.reasons
