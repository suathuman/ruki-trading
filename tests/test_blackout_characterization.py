"""Characterization tests: src/risk/blackout.py at exact window boundaries.

Config (config/base.yaml): earnings -2d/+1d, macro -30min/+15min,
session open 5 min (exclusive end), session close 10 min (inclusive).
Event windows are inclusive at both ends (events_within uses <=).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from src.data.calendar import CalendarEvent, MarketCalendar
from src.risk.blackout import (
    EARNINGS,
    HALTED,
    MACRO,
    MARKET_CLOSED,
    SESSION_CLOSE,
    SESSION_OPEN,
    STALE_DATA,
    WIDE_SPREAD,
    BlackoutChecker,
)

# Monday 2026-03-09 (EDT): session 13:30-20:00 UTC.
OPEN = datetime(2026, 3, 9, 13, 30, tzinfo=UTC)
MID = datetime(2026, 3, 9, 16, 0, tzinfo=UTC)
SEC = timedelta(seconds=1)


@pytest.fixture(scope="module")
def _shared_calendar() -> MarketCalendar:
    # Building a NYSE calendar is slow; share one and reset its events per test.
    return MarketCalendar("NYSE")


@pytest.fixture
def cal(_shared_calendar) -> MarketCalendar:
    _shared_calendar.clear_events()
    yield _shared_calendar
    _shared_calendar.clear_events()


@pytest.fixture
def chk(config, cal) -> BlackoutChecker:
    return BlackoutChecker(config.blackouts, cal)


def codes(chk, ts, **kw) -> set[str]:
    kw.setdefault("require_open_session", False)
    return {r.code for r in chk.check("AAPL", ts, **kw)}


class TestEarningsWindow:
    E = datetime(2026, 3, 11, 20, 30, tzinfo=UTC)  # Wed after close

    @pytest.fixture(autouse=True)
    def _event(self, cal):
        cal.add_event(CalendarEvent("earnings", "AAPL Q1", self.E, "AAPL"))

    def test_exactly_two_days_before_is_blocked(self, chk):
        assert EARNINGS in codes(chk, self.E - timedelta(days=2))

    def test_one_second_earlier_than_window_is_free(self, chk):
        assert EARNINGS not in codes(chk, self.E - timedelta(days=2) - SEC)

    def test_event_instant_is_blocked(self, chk):
        assert EARNINGS in codes(chk, self.E)

    def test_exactly_one_day_after_is_blocked(self, chk):
        assert EARNINGS in codes(chk, self.E + timedelta(days=1))

    def test_one_second_after_window_is_free(self, chk):
        assert EARNINGS not in codes(chk, self.E + timedelta(days=1) + SEC)

    def test_other_ticker_unaffected_and_none_ticker_event_ignored(self, chk, cal):
        assert EARNINGS not in {
            r.code for r in chk.check("MSFT", self.E, require_open_session=False)
        }
        cal.add_event(CalendarEvent("earnings", "orphan", self.E, None))
        assert EARNINGS not in {
            r.code for r in chk.check("MSFT", self.E, require_open_session=False)
        }

    def test_message_names_ticker_and_window(self, chk):
        (r,) = [
            x for x in chk.check("AAPL", self.E, require_open_session=False) if x.code == EARNINGS
        ]
        assert "AAPL" in r.message and "-2g/+1g" in r.message and "2026-03-11 20:30" in r.message

    def test_two_events_give_two_reasons(self, chk, cal):
        cal.add_event(CalendarEvent("earnings", "AAPL Q1b", self.E + timedelta(hours=1), "AAPL"))
        got = [
            r for r in chk.check("AAPL", self.E, require_open_session=False) if r.code == EARNINGS
        ]
        assert len(got) == 2

    def test_earnings_is_not_a_macro_reason(self, chk):
        assert MACRO not in codes(chk, self.E)


class TestMacroWindow:
    M = datetime(2026, 3, 11, 18, 0, tzinfo=UTC)  # FOMC-style 14:00 ET

    @pytest.fixture(autouse=True)
    def _event(self, cal):
        cal.add_event(CalendarEvent("macro", "FOMC", self.M))

    def test_exactly_30_min_before_blocked(self, chk):
        assert MACRO in codes(chk, self.M - timedelta(minutes=30))

    def test_one_second_before_window_free(self, chk):
        assert MACRO not in codes(chk, self.M - timedelta(minutes=30) - SEC)

    def test_exactly_15_min_after_blocked(self, chk):
        assert MACRO in codes(chk, self.M + timedelta(minutes=15))

    def test_one_second_after_window_free(self, chk):
        assert MACRO not in codes(chk, self.M + timedelta(minutes=15) + SEC)

    def test_applies_to_every_ticker(self, chk):
        for t in ("AAPL", "XOM", "ZZZZ"):
            assert MACRO in {r.code for r in chk.check(t, self.M, require_open_session=False)}

    def test_macro_event_with_ticker_set_still_applies_to_all(self, chk, cal):
        cal.clear_events()
        cal.add_event(CalendarEvent("macro", "x", self.M, "AAPL"))
        # events_within(ticker=None) does not filter: documents current behaviour.
        assert MACRO in {r.code for r in chk.check("XOM", self.M, require_open_session=False)}

    def test_window_is_asymmetric(self, chk):
        assert MACRO in codes(chk, self.M - timedelta(minutes=20))
        assert MACRO not in codes(chk, self.M + timedelta(minutes=20))

    def test_unknown_event_kind_never_blocks(self, chk, cal):
        cal.clear_events()
        cal.add_event(CalendarEvent("dividend", "d", self.M, "AAPL"))
        assert not codes(chk, self.M)


class TestSessionEdgesAcrossDstAndHalfDays:
    @pytest.mark.parametrize(
        "open_utc",
        [
            datetime(2026, 3, 6, 14, 30, tzinfo=UTC),  # EST
            datetime(2026, 3, 9, 13, 30, tzinfo=UTC),  # EDT
            datetime(2026, 11, 2, 14, 30, tzinfo=UTC),  # EST again
        ],
    )
    def test_open_window_end_exclusive(self, chk, open_utc):
        assert SESSION_OPEN in codes(chk, open_utc)  # from_open 0
        assert SESSION_OPEN in codes(chk, open_utc + timedelta(minutes=5) - SEC)
        assert SESSION_OPEN not in codes(chk, open_utc + timedelta(minutes=5))

    @pytest.mark.parametrize(
        "close_utc",
        [
            datetime(2026, 3, 6, 21, 0, tzinfo=UTC),
            datetime(2026, 3, 9, 20, 0, tzinfo=UTC),
            datetime(2026, 11, 27, 18, 0, tzinfo=UTC),  # half day
            datetime(2026, 12, 24, 18, 0, tzinfo=UTC),  # half day
        ],
    )
    def test_close_window_start_inclusive(self, chk, close_utc):
        assert SESSION_CLOSE in codes(
            chk, close_utc - timedelta(minutes=10)
        )  # to_close == 10 exactly
        assert SESSION_CLOSE not in codes(chk, close_utc - timedelta(minutes=10) - SEC)
        assert SESSION_CLOSE in codes(chk, close_utc - SEC)

    def test_close_instant_itself_is_market_closed(self, chk):
        got = {r.code for r in chk.check("AAPL", datetime(2026, 3, 9, 20, 0, tzinfo=UTC))}
        assert got == {MARKET_CLOSED}

    @pytest.mark.parametrize(
        "ts",
        [
            datetime(2026, 3, 8, 15, 0, tzinfo=UTC),  # Sunday
            datetime(2026, 7, 3, 15, 0, tzinfo=UTC),  # Independence Day observed
            datetime(2026, 11, 26, 15, 0, tzinfo=UTC),  # Thanksgiving
            datetime(2026, 12, 25, 15, 0, tzinfo=UTC),
            datetime(2026, 3, 9, 13, 29, 59, tzinfo=UTC),  # 1 s before open
        ],
    )
    def test_closed_days_give_market_closed_only(self, chk, ts):
        assert {r.code for r in chk.check("AAPL", ts)} == {MARKET_CLOSED}

    def test_require_open_session_false_skips_market_closed(self, chk):
        assert (
            chk.check("AAPL", datetime(2026, 3, 8, 15, 0, tzinfo=UTC), require_open_session=False)
            == []
        )

    def test_half_day_afternoon_not_blocked_before_window(self, chk):
        assert chk.check("AAPL", datetime(2026, 11, 27, 16, 0, tzinfo=UTC)) == []

    def test_regular_close_time_is_open_on_half_day_only_until_18(self, chk):
        assert {r.code for r in chk.check("AAPL", datetime(2026, 11, 27, 19, 0, tzinfo=UTC))} == {
            MARKET_CLOSED
        }

    def test_mid_session_clean(self, chk):
        assert chk.check("AAPL", MID) == []
        assert not chk.is_blacked_out("AAPL", MID)

    def test_naive_timestamp_rejected(self, chk):
        with pytest.raises(ValueError, match="naive"):
            chk.check("AAPL", datetime(2026, 3, 9, 16, 0))

    def test_non_utc_aware_timestamp_is_converted(self, chk):
        from zoneinfo import ZoneInfo

        et = datetime(2026, 3, 9, 9, 33, tzinfo=ZoneInfo("America/New_York"))  # 13:33 UTC
        assert {r.code for r in chk.check("AAPL", et)} == {SESSION_OPEN}


class TestInstrumentState:
    def test_halted(self, chk):
        assert {r.code for r in chk.check("AAPL", MID, is_halted=True)} == {HALTED}

    def test_spread_equal_to_limit_allowed_strictly_greater_blocked(self, chk):
        assert chk.check("AAPL", MID, spread_ratio=3.0, max_spread_multiple=3.0) == []
        got = chk.check("AAPL", MID, spread_ratio=3.0001, max_spread_multiple=3.0)
        assert [r.code for r in got] == [WIDE_SPREAD]

    def test_spread_none_means_unknown_and_passes(self, chk):
        assert chk.check("AAPL", MID, spread_ratio=None) == []

    def test_feed_silence_boundary(self, chk):
        assert chk.check("AAPL", MID, feed_silence_seconds=5.0, max_staleness_seconds=5.0) == []
        got = chk.check("AAPL", MID, feed_silence_seconds=5.01, max_staleness_seconds=5.0)
        assert [r.code for r in got] == [STALE_DATA] and "BESLEME" in got[0].message

    def test_quote_age_uses_quote_limit_when_given(self, chk):
        kw = dict(max_staleness_seconds=5.0, max_quote_age_seconds=900.0)
        assert chk.check("AAPL", MID, data_age_seconds=900.0, **kw) == []
        got = chk.check("AAPL", MID, data_age_seconds=900.5, **kw)
        assert [r.code for r in got] == [STALE_DATA] and "kotasyon" in got[0].message

    def test_quote_age_falls_back_to_staleness_limit_when_no_quote_limit(self, chk):
        assert chk.check("AAPL", MID, data_age_seconds=5.0, max_staleness_seconds=5.0) == []
        got = chk.check("AAPL", MID, data_age_seconds=5.1, max_staleness_seconds=5.0)
        assert [r.code for r in got] == [STALE_DATA] and "veri" in got[0].message

    def test_data_age_none_passes(self, chk):
        assert chk.check("AAPL", MID, data_age_seconds=None, feed_silence_seconds=None) == []

    def test_quote_limit_zero_is_falsy_label_but_still_a_limit(self, chk):
        # max_quote_age_seconds=0.0 is "not None" -> used as the limit; label falls to 'veri'.
        got = chk.check("AAPL", MID, data_age_seconds=1.0, max_quote_age_seconds=0.0)
        assert [r.code for r in got] == [STALE_DATA] and got[0].message.startswith("veri")

    def test_dead_feed_and_old_quote_give_two_stale_reasons(self, chk):
        got = chk.check(
            "AAPL",
            MID,
            feed_silence_seconds=60.0,
            data_age_seconds=2000.0,
            max_quote_age_seconds=900.0,
        )
        assert [r.code for r in got] == [STALE_DATA, STALE_DATA]

    def test_all_rules_accumulate_in_documented_order(self, chk, cal):
        cal.add_event(CalendarEvent("macro", "CPI", OPEN))
        cal.add_event(CalendarEvent("earnings", "AAPL", OPEN, "AAPL"))
        got = [
            r.code
            for r in chk.check(
                "AAPL", OPEN, is_halted=True, spread_ratio=9.0, feed_silence_seconds=99.0,
                data_age_seconds=99.0,
            )
        ]  # fmt: skip
        assert got == [SESSION_OPEN, EARNINGS, MACRO, HALTED, WIDE_SPREAD, STALE_DATA, STALE_DATA]

    def test_is_blacked_out_passthrough(self, chk):
        assert chk.is_blacked_out("AAPL", MID, is_halted=True)
