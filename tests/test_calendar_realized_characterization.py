"""Characterization: MarketCalendar (sessions, half-days, holidays, DST,
events) and RealizedCostTracker (slippage sign, penalties, persistence)."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta

import pytest

from src.core.types import Direction
from src.cost.realized import RealizedCostTracker, SlippageObservation, StrategyPenalty
from src.data.calendar import CalendarEvent, MarketCalendar, Session, get_calendar


def utc(y, m, d, h=0, mi=0) -> datetime:  # noqa: ANN001
    return datetime(y, m, d, h, mi, tzinfo=UTC)


# ---------------------------------------------------------------- calendar


@pytest.fixture(scope="module")
def calendar() -> MarketCalendar:
    """Module-scoped: building the schedule is slow and the calendar is read-only here
    (the one test that mutates events clears them again)."""
    return MarketCalendar("NYSE")


def test_regular_session_edt_and_est(calendar):  # noqa: ANN001
    (summer,) = calendar.sessions_between(date(2026, 7, 1), date(2026, 7, 1))
    assert summer.open_utc == utc(2026, 7, 1, 13, 30)  # EDT = UTC-4
    assert summer.close_utc == utc(2026, 7, 1, 20, 0)
    (winter,) = calendar.sessions_between(date(2026, 1, 7), date(2026, 1, 7))
    assert winter.open_utc == utc(2026, 1, 7, 14, 30)  # EST = UTC-5
    assert winter.close_utc == utc(2026, 1, 7, 21, 0)


def test_dst_spring_forward_shifts_utc_open_by_one_hour(calendar):  # noqa: ANN001
    fri, mon = calendar.sessions_between(date(2026, 3, 6), date(2026, 3, 9))
    assert (fri.open_utc.hour, fri.open_utc.minute) == (14, 30)
    assert (mon.open_utc.hour, mon.open_utc.minute) == (13, 30)
    # Local ET open/close wall-clock stays 09:30-16:00 across the shift.
    assert mon.close_utc - mon.open_utc == timedelta(hours=6, minutes=30)


def test_dst_fall_back_shifts_utc_open_by_one_hour(calendar):  # noqa: ANN001
    fri, mon = calendar.sessions_between(date(2026, 10, 30), date(2026, 11, 2))
    assert fri.open_utc.hour == 13 and mon.open_utc.hour == 14


def test_session_for_boundaries_open_inclusive_close_exclusive(calendar):  # noqa: ANN001
    open_ = utc(2026, 3, 3, 14, 30)
    close = utc(2026, 3, 3, 21, 0)
    assert calendar.session_for(open_ - timedelta(seconds=1)) is None
    assert calendar.session_for(open_) is not None
    assert calendar.session_for(close - timedelta(seconds=1)) is not None
    assert calendar.session_for(close) is None
    assert calendar.is_open(open_) and not calendar.is_open(close)


def test_session_for_rejects_naive_datetime(calendar):  # noqa: ANN001
    with pytest.raises(ValueError, match="naive"):
        calendar.session_for(datetime(2026, 3, 3, 16, 0))


def test_is_open_defaults_to_now(calendar, monkeypatch):  # noqa: ANN001
    import src.data.calendar as cal

    monkeypatch.setattr(cal, "now_utc", lambda: utc(2026, 3, 3, 16, 0))
    assert calendar.is_open() is True
    monkeypatch.setattr(cal, "now_utc", lambda: utc(2026, 3, 7, 16, 0))  # Saturday
    assert calendar.is_open() is False


@pytest.mark.parametrize(
    "holiday",
    [
        date(2025, 12, 25),  # Christmas
        date(2026, 1, 1),  # New Year
        date(2026, 1, 19),  # MLK
        date(2026, 4, 3),  # Good Friday
        date(2026, 6, 19),  # Juneteenth
        date(2026, 7, 3),  # Independence Day observed (Jul 4 is Saturday)
        date(2026, 11, 26),  # Thanksgiving
    ],
)
def test_holidays_have_no_session(calendar, holiday):  # noqa: ANN001
    assert calendar.trading_days(holiday, holiday) == []
    assert (
        calendar.session_for(datetime.combine(holiday, datetime.min.time(), UTC).replace(hour=16))
        is None
    )


def test_weekend_has_no_session(calendar):  # noqa: ANN001
    assert calendar.trading_days(date(2026, 3, 7), date(2026, 3, 8)) == []


@pytest.mark.parametrize(
    ("day", "close_utc_hour"),
    [
        (date(2025, 11, 28), 18),  # day after Thanksgiving, EST: 13:00 ET = 18:00 UTC
        (date(2025, 12, 24), 18),  # Christmas Eve, EST
        (date(2025, 7, 3), 17),  # day before July 4, EDT: 13:00 ET = 17:00 UTC
    ],
)
def test_half_days_close_at_1pm_et(calendar, day, close_utc_hour):  # noqa: ANN001
    (s,) = calendar.sessions_between(day, day)
    assert s.close_utc.hour == close_utc_hour and s.close_utc.minute == 0
    assert s.minutes_to_close(utc(day.year, day.month, day.day, close_utc_hour - 1)) == 60
    # The normal-close hour must be closed on a half-day.
    after = utc(day.year, day.month, day.day, close_utc_hour, 30)
    assert calendar.session_for(after) is None


def test_trading_days_skips_weekend_and_holiday(calendar):  # noqa: ANN001
    days = calendar.trading_days(date(2026, 1, 15), date(2026, 1, 21))
    assert days == [date(2026, 1, 15), date(2026, 1, 16), date(2026, 1, 20), date(2026, 1, 21)]


def test_sessions_between_empty_when_end_before_start_is_handled(calendar):  # noqa: ANN001
    assert calendar.sessions_between(date(2026, 3, 7), date(2026, 3, 7)) == []


def test_next_session_after_friday_close_is_monday(calendar):  # noqa: ANN001
    nxt = calendar.next_session(utc(2026, 3, 6, 22, 0))
    assert nxt.day == date(2026, 3, 9)
    assert nxt.open_utc == utc(2026, 3, 9, 13, 30)  # DST-shifted open


def test_next_session_before_open_returns_same_day_and_skips_holiday(calendar):  # noqa: ANN001
    assert calendar.next_session(utc(2026, 3, 3, 10, 0)).day == date(2026, 3, 3)
    after_mlk_eve = calendar.next_session(utc(2026, 1, 16, 22, 0))  # Fri -> Mon is MLK
    assert after_mlk_eve.day == date(2026, 1, 20)


def test_next_session_exactly_at_open_is_strictly_later(calendar):  # noqa: ANN001
    nxt = calendar.next_session(utc(2026, 3, 3, 14, 30))
    assert nxt.day == date(2026, 3, 4)


def test_session_helpers_minutes():
    s = Session(date(2026, 3, 3), utc(2026, 3, 3, 14, 30), utc(2026, 3, 3, 21, 0))
    assert s.minutes_from_open(utc(2026, 3, 3, 15, 0)) == 30
    assert s.minutes_to_close(utc(2026, 3, 3, 20, 0)) == 60
    assert s.minutes_from_open(utc(2026, 3, 3, 14, 0)) == -30


def test_events_crud_and_filters(calendar):  # noqa: ANN001
    e1 = CalendarEvent("earnings", "AAPL Q1", utc(2026, 3, 3, 21, 0), "AAPL")
    e2 = CalendarEvent("macro", "CPI", utc(2026, 3, 3, 13, 30))
    e3 = CalendarEvent("earnings", "MSFT Q1", utc(2026, 3, 3, 21, 0), "MSFT")
    calendar.add_event(e1)
    calendar.add_events([e2, e3])
    assert calendar.events == [e1, e2, e3]
    assert calendar.events is not calendar.events  # defensive copy
    assert calendar.earnings_for("AAPL") == [e1]
    assert calendar.macro_events() == [e2]
    calendar.clear_events()
    assert calendar.events == []


def test_events_within_asymmetric_window_and_ticker_filter(calendar):  # noqa: ANN001
    macro = CalendarEvent("macro", "FOMC", utc(2026, 3, 3, 19, 0))
    aapl = CalendarEvent("earnings", "AAPL", utc(2026, 3, 3, 19, 0), "AAPL")
    calendar.add_events([macro, aapl])
    before, after = timedelta(minutes=30), timedelta(minutes=15)
    at = lambda m: utc(2026, 3, 3, 19, 0) + timedelta(minutes=m)  # noqa: E731
    assert calendar.events_within(at(-30), before, after, "AAPL") == [macro, aapl]  # inclusive
    assert calendar.events_within(at(-31), before, after, "AAPL") == []
    assert calendar.events_within(at(15), before, after, "AAPL") == [macro, aapl]
    assert calendar.events_within(at(16), before, after, "AAPL") == []
    # Other ticker only sees the ticker-less macro event.
    assert calendar.events_within(at(0), before, after, "MSFT") == [macro]
    # No ticker filter returns all.
    assert len(calendar.events_within(at(0), before, after)) == 2
    calendar.clear_events()


def test_get_calendar_is_cached_per_exchange():
    assert get_calendar("NYSE") is get_calendar("NYSE")
    assert isinstance(get_calendar("NYSE"), MarketCalendar)


# ---------------------------------------------------------------- realized cost


def _obs(
    strategy="s",
    expected=100.0,
    filled=100.0,
    size=10.0,
    direction=Direction.LONG,
    modeled=1.0,
    ts=None,
) -> SlippageObservation:  # noqa: ANN001
    return SlippageObservation(
        strategy,
        "AAPL",
        "trend",
        ts or utc(2026, 3, 3, 16, 0),
        expected,
        filled,
        size,
        direction,
        modeled,
    )


@pytest.mark.parametrize(
    ("direction", "filled", "per_share"),
    [
        (Direction.LONG, 100.5, 0.5),  # paid up: bad
        (Direction.LONG, 99.5, -0.5),  # better fill: favourable
        (Direction.SHORT, 99.5, 0.5),  # sold lower: bad
        (Direction.SHORT, 100.5, -0.5),
    ],
)
def test_slippage_sign_convention(direction, filled, per_share):  # noqa: ANN001
    o = _obs(direction=direction, filled=filled)
    assert o.slippage_per_share == pytest.approx(per_share)
    assert o.slippage_usd == pytest.approx(per_share * 10)


def test_slippage_uses_absolute_size_for_negative_size():
    assert _obs(size=-10.0, filled=100.5).slippage_usd == pytest.approx(5.0)


def test_favourable_slippage_never_reduces_realized_cost():
    o = _obs(filled=99.0, modeled=2.0)
    assert o.realized_cost_usd == 2.0 and o.ratio == 1.0


def test_ratio_edge_cases():
    assert _obs(modeled=0.0, filled=100.0).ratio == 1.0
    assert _obs(modeled=0.0, filled=101.0).ratio == float("inf")
    assert _obs(modeled=2.0, filled=100.2).ratio == pytest.approx((2.0 + 2.0) / 2.0)


@pytest.fixture
def tracker(config):  # noqa: ANN001
    cfg = config.cost.model_copy(
        update={"strategy_penalty_threshold": 1.5, "penalty_weeks_to_disable": 3}
    )
    return RealizedCostTracker(cfg)


def test_record_and_observations_copy(tracker):  # noqa: ANN001
    tracker.record(_obs())
    assert len(tracker.observations) == 1
    tracker.observations.clear()
    assert len(tracker.observations) == 1


def test_mean_ratio_none_cases_and_since(tracker):  # noqa: ANN001
    assert tracker.mean_ratio("s") is None
    tracker.record(_obs(modeled=0.0))
    assert tracker.mean_ratio("s") is None  # modeled sum == 0
    t0 = utc(2026, 3, 3, 16)
    tracker.record(_obs(modeled=1.0, filled=100.1, ts=t0))  # realized 2.0
    tracker.record(_obs(modeled=1.0, filled=100.0, ts=t0 + timedelta(days=2)))
    assert tracker.mean_ratio("s", since=t0 + timedelta(days=1)) == 1.0
    assert tracker.mean_ratio("other") is None


def _week_obs(tracker, ratio_fill, n=3, end=None):  # noqa: ANN001
    end = end or utc(2026, 3, 7)
    for i in range(n):
        tracker.record(_obs(filled=ratio_fill, modeled=1.0, ts=end - timedelta(days=1 + i)))
    return end


def test_evaluate_week_ignores_too_few_observations(tracker):  # noqa: ANN001
    end = _week_obs(tracker, 105.0, n=2)
    pens = tracker.evaluate_week(end)
    assert pens["s"].history == [] and pens["s"].consecutive_breach_weeks == 0
    assert tracker.weight_multiplier("s") == 1.0 and not tracker.is_disabled("s")


def test_evaluate_week_breach_halves_weight_then_disables_after_n_weeks(tracker):  # noqa: ANN001
    end = utc(2026, 3, 7)
    for week in range(3):
        wk_end = end + timedelta(days=7 * week)
        _week_obs(tracker, 101.0, end=wk_end)  # slip 10 -> ratio 11 > 1.5
        tracker.evaluate_week(wk_end)
        p = tracker.penalty_for("s")
        assert p.consecutive_breach_weeks == week + 1
        if week < 2:
            assert p.weight_multiplier == pytest.approx(0.5 ** (week + 1)) and not p.disabled
    assert p.disabled and p.weight_multiplier == 0.0
    assert tracker.weight_multiplier("s") == 0.0 and tracker.is_disabled("s")
    assert len(p.history) == 3


def test_evaluate_week_recovery_is_slow_and_resets_counter(tracker):  # noqa: ANN001
    end = utc(2026, 3, 7)
    _week_obs(tracker, 101.0, end=end)
    tracker.evaluate_week(end)  # weight 0.5, breach 1
    end2 = end + timedelta(days=7)
    _week_obs(tracker, 100.0, end=end2)  # ratio 1.0 -> OK week
    tracker.evaluate_week(end2)
    p = tracker.penalty_for("s")
    assert p.consecutive_breach_weeks == 0
    assert p.weight_multiplier == pytest.approx(0.75)  # 0.5 * 1.5, not instantly 1.0


def test_recovery_from_zero_weight_starts_at_quarter_and_disabled_stays_zero(tracker):  # noqa: ANN001
    p = tracker.penalty_for("s")
    p.weight_multiplier = 0.0
    end = _week_obs(tracker, 100.0)
    tracker.evaluate_week(end)
    assert p.weight_multiplier == 0.25
    p.disabled, p.weight_multiplier = True, 0.0
    end2 = end + timedelta(days=7)
    _week_obs(tracker, 100.0, end=end2)
    tracker.evaluate_week(end2)
    assert p.weight_multiplier == 0.0 and p.disabled


def test_evaluate_week_zero_modeled_cost_is_infinite_ratio_breach(tracker):  # noqa: ANN001
    end = utc(2026, 3, 7)
    for i in range(3):
        tracker.record(_obs(modeled=0.0, filled=100.0, ts=end - timedelta(days=i + 1)))
    tracker.evaluate_week(end)
    assert tracker.penalty_for("s").history[-1][1] == float("inf")
    assert tracker.penalty_for("s").consecutive_breach_weeks == 1


def test_evaluate_week_window_excludes_older_and_future(tracker):  # noqa: ANN001
    end = utc(2026, 3, 7)
    tracker.record(_obs(ts=end - timedelta(days=8), filled=110.0))
    tracker.record(_obs(ts=end + timedelta(hours=1), filled=110.0))
    for i in range(3):
        tracker.record(_obs(ts=end - timedelta(days=i), filled=100.0))
    tracker.evaluate_week(end)
    assert tracker.penalty_for("s").history[-1][1] == 1.0


def test_evaluate_week_defaults_to_now(tracker, monkeypatch):  # noqa: ANN001
    import src.cost.realized as realized

    now = utc(2026, 3, 7)
    monkeypatch.setattr(realized, "now_utc", lambda: now)
    for i in range(3):
        tracker.record(_obs(ts=now - timedelta(days=i)))
    assert "s" in tracker.evaluate_week()


def test_report_texts(tracker):  # noqa: ANN001
    assert "kayit yok" in tracker.report()
    tracker.penalty_for("fresh")  # no history yet
    end = _week_obs(tracker, 101.0)
    tracker.evaluate_week(end)
    tracker._penalties["s"].disabled = True
    rep = tracker.report()
    assert "DURDURULDU" in rep and "fresh" in rep and "x1.00" in rep and "11.00x" in rep


def test_strategy_penalty_note_normalizes_utc():
    p = StrategyPenalty("x")
    p.note(utc(2026, 3, 7), 1.2)
    assert p.history == [(utc(2026, 3, 7), 1.2)]


def test_persist_false_never_touches_db(config, monkeypatch):  # noqa: ANN001
    t = RealizedCostTracker(config.cost, persist=False)
    monkeypatch.setattr(RealizedCostTracker, "_store", lambda *_a: pytest.fail("must not persist"))
    t.record(_obs())


def test_persist_failure_is_swallowed_and_logged(config, monkeypatch, caplog):  # noqa: ANN001
    import src.db.session as sess

    def boom():  # noqa: ANN202
        raise RuntimeError("db down")

    monkeypatch.setattr(sess, "session_scope", boom)
    t = RealizedCostTracker(config.cost, persist=True)
    with caplog.at_level(logging.WARNING):
        t.record(_obs())
    assert len(t.observations) == 1  # kept in memory
    assert "kaydedilemedi" in caplog.text


@pytest.mark.xfail(
    strict=True,
    reason=(
        "BUG: src/cost/realized.py:_store passes trade_id=None but costs.trade_id is "
        "NOT NULL (src/db/models.py CostRecord, migration 41b8ab52a126) -> "
        "IntegrityError swallowed by the except; the costs table is never written"
    ),
)
def test_persist_true_actually_writes_costs_row(config, db_engine):  # noqa: ANN001
    from src.db.models import CostRecord
    from src.db.session import session_scope

    t = RealizedCostTracker(config.cost, persist=True)
    t.record(_obs(filled=100.1, modeled=1.0))
    with session_scope() as s:
        rows = s.query(CostRecord).all()
        assert len(rows) == 1
        assert rows[0].realized_slippage_usd == pytest.approx(1.0)
