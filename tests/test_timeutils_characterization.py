"""Characterization tests for src/utils/timeutils.py.

Explicit dates around the 2026 DST transitions:
  US spring forward  2026-03-08 (07:00 UTC = 02:00 EST -> 03:00 EDT)
  EU spring forward  2026-03-29 (01:00 UTC)
  EU fall back       2026-10-25 (01:00 UTC)
  US fall back       2026-11-01 (06:00 UTC = 02:00 EDT -> 01:00 EST)
Between 03-08 and 03-29 and between 10-25 and 11-01 Zurich is only 5 h
ahead of New York instead of 6 h.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from src.data.calendar import MarketCalendar
from src.utils.timeutils import (
    DISPLAY_TZ,
    MARKET_TZ,
    ensure_utc,
    floor_to_timeframe,
    fmt_display,
    is_stale,
    now_utc,
    timeframe_delta,
    timeframe_minutes,
    to_display,
    to_market,
)


def u(*args) -> datetime:
    return datetime(*args, tzinfo=UTC)


class TestEnsureUtc:
    def test_naive_rejected(self):
        with pytest.raises(ValueError, match="naive"):
            ensure_utc(datetime(2026, 3, 8, 12, 0))

    def test_aware_non_utc_converted(self):
        plus2 = timezone(timedelta(hours=2))
        out = ensure_utc(datetime(2026, 3, 8, 12, 0, tzinfo=plus2))
        assert out == u(2026, 3, 8, 10, 0)
        assert out.utcoffset() == timedelta(0)

    def test_now_utc_is_aware_utc(self):
        assert now_utc().utcoffset() == timedelta(0)

    def test_naive_rejected_by_to_market_and_to_display(self):
        naive = datetime(2026, 3, 8, 12, 0)
        with pytest.raises(ValueError):
            to_market(naive)
        with pytest.raises(ValueError):
            to_display(naive)


class TestDstConversions:
    @pytest.mark.parametrize(
        "utc, et_offset_h",
        [
            (u(2026, 3, 8, 6, 59), -5),  # 01:59 EST, last minute before the jump
            (u(2026, 3, 8, 7, 0), -4),  # 03:00 EDT, 02:xx does not exist
            (u(2026, 11, 1, 5, 59), -4),  # 01:59 EDT (first pass)
            (u(2026, 11, 1, 6, 0), -5),  # 01:00 EST (second pass of 01:xx)
        ],
    )
    def test_us_transition_offsets(self, utc, et_offset_h):
        assert to_market(utc).utcoffset() == timedelta(hours=et_offset_h)
        assert to_market(utc).astimezone(UTC) == utc  # round-trips

    @pytest.mark.parametrize(
        "utc, zone, wall",
        [
            (u(2026, 3, 29, 0, 59), "CET", "2026-03-29 01:59 CET"),
            (u(2026, 3, 29, 1, 0), "CEST", "2026-03-29 03:00 CEST"),
            (u(2026, 10, 25, 0, 59), "CEST", "2026-10-25 02:59 CEST"),
            (u(2026, 10, 25, 1, 0), "CET", "2026-10-25 02:00 CET"),
        ],
    )
    def test_eu_transitions_in_fmt_display(self, utc, zone, wall):
        assert fmt_display(utc) == wall
        assert to_display(utc).tzname() == zone

    def test_zurich_et_gap_is_five_hours_in_march_window(self):
        t = u(2026, 3, 15, 15, 0)  # US already EDT, EU still CET
        gap = to_display(t).utcoffset() - to_market(t).utcoffset()
        assert gap == timedelta(hours=5)

    def test_zurich_et_gap_is_five_hours_in_october_window(self):
        t = u(2026, 10, 28, 15, 0)  # EU already CET, US still EDT
        gap = to_display(t).utcoffset() - to_market(t).utcoffset()
        assert gap == timedelta(hours=5)

    def test_zurich_et_gap_is_six_hours_otherwise(self):
        for t in (u(2026, 1, 15, 15, 0), u(2026, 7, 15, 15, 0)):
            assert to_display(t).utcoffset() - to_market(t).utcoffset() == timedelta(hours=6)

    def test_tz_constants(self):
        assert str(MARKET_TZ) == "America/New_York"
        assert str(DISPLAY_TZ) == "Europe/Zurich"

    def test_wall_clock_one_hour_after_us_fall_back_is_distinct(self):
        # Two different UTC instants share the same ET wall time 01:30.
        first = to_market(u(2026, 11, 1, 5, 30))
        second = to_market(u(2026, 11, 1, 6, 30))
        assert (first.hour, first.minute) == (second.hour, second.minute) == (1, 30)
        assert first.utcoffset() != second.utcoffset()


class TestSessionBoundariesAcrossDst:
    """The NYSE session shifts by one UTC hour with US DST, not with EU DST."""

    cal = MarketCalendar("NYSE")

    @pytest.mark.parametrize(
        "day, open_utc, close_utc",
        [
            ((2026, 3, 6), (14, 30), (21, 0)),  # Fri before US jump (EST)
            ((2026, 3, 9), (13, 30), (20, 0)),  # Mon after US jump (EDT)
            ((2026, 3, 30), (13, 30), (20, 0)),  # EU jumped on 03-29: no change
            ((2026, 10, 26), (13, 30), (20, 0)),  # EU fell back 10-25: no change
            ((2026, 10, 30), (13, 30), (20, 0)),  # Fri before US fall back (EDT)
            ((2026, 11, 2), (14, 30), (21, 0)),  # Mon after US fall back (EST)
        ],
    )
    def test_session_utc_bounds(self, day, open_utc, close_utc):
        (s,) = self.cal.sessions_between(datetime(*day).date(), datetime(*day).date())
        assert (s.open_utc.hour, s.open_utc.minute) == open_utc
        assert (s.close_utc.hour, s.close_utc.minute) == close_utc

    def test_is_open_exact_open_inclusive_close_exclusive(self):
        assert not self.cal.is_open(u(2026, 3, 9, 13, 29, 59))
        assert self.cal.is_open(u(2026, 3, 9, 13, 30))
        assert self.cal.is_open(u(2026, 3, 9, 19, 59, 59))
        assert not self.cal.is_open(u(2026, 3, 9, 20, 0))

    def test_stale_winter_hours_closed_in_summer_time(self):
        # 14:30 UTC on 03-06 (EST) is the open; the same UTC time in EDT is 10:30 ET.
        assert not self.cal.is_open(u(2026, 3, 6, 14, 29))
        assert self.cal.is_open(u(2026, 3, 6, 14, 30))
        assert self.cal.is_open(u(2026, 3, 9, 14, 30))  # EDT: already 1h in

    @pytest.mark.parametrize(
        "day", [(2026, 7, 3), (2026, 11, 26), (2026, 12, 25), (2026, 3, 8), (2026, 3, 7)]
    )
    def test_holidays_and_weekends_closed(self, day):
        # 07-03 Independence Day observed, 11-26 Thanksgiving, 12-25, Sun, Sat.
        assert not self.cal.is_open(datetime(*day, 16, 0, tzinfo=UTC))

    @pytest.mark.parametrize("day", [(2026, 11, 27), (2026, 12, 24)])
    def test_half_days_close_at_13_et(self, day):
        (s,) = self.cal.sessions_between(datetime(*day).date(), datetime(*day).date())
        assert s.close_utc == datetime(*day, 18, 0, tzinfo=UTC)
        assert self.cal.is_open(datetime(*day, 17, 59, tzinfo=UTC))
        assert not self.cal.is_open(datetime(*day, 18, 0, tzinfo=UTC))
        assert s.minutes_to_close(datetime(*day, 17, 50, tzinfo=UTC)) == pytest.approx(10.0)

    def test_session_for_late_utc_evening_belongs_to_nothing_after_close(self):
        assert self.cal.session_for(u(2026, 3, 9, 23, 30)) is None


class TestFloorToTimeframe:
    def test_daily_floor_is_et_midnight_in_utc_after_spring_forward(self):
        # ET midnight of 03-08 is still EST: 05:00 UTC.
        assert floor_to_timeframe(u(2026, 3, 8, 12, 0), "1d") == u(2026, 3, 8, 5, 0)
        # ET midnight of 03-09 is EDT: 04:00 UTC.
        assert floor_to_timeframe(u(2026, 3, 9, 12, 0), "1d") == u(2026, 3, 9, 4, 0)

    def test_daily_floor_boundary_minute_before_et_midnight(self):
        # 04:59 UTC on 03-08 = 23:59 EST on 03-07 -> belongs to 03-07 bar.
        assert floor_to_timeframe(u(2026, 3, 8, 4, 59), "1d") == u(2026, 3, 7, 5, 0)
        assert floor_to_timeframe(u(2026, 3, 8, 5, 0), "1d") == u(2026, 3, 8, 5, 0)

    def test_daily_floor_around_us_fall_back(self):
        # 11-01 is 25 h long in ET: bars 04:00Z .. 05:00Z next day.
        assert floor_to_timeframe(u(2026, 11, 1, 3, 59), "1d") == u(2026, 10, 31, 4, 0)
        assert floor_to_timeframe(u(2026, 11, 1, 4, 0), "1d") == u(2026, 11, 1, 4, 0)
        assert floor_to_timeframe(u(2026, 11, 2, 4, 59), "1d") == u(2026, 11, 1, 4, 0)
        assert floor_to_timeframe(u(2026, 11, 2, 5, 0), "1d") == u(2026, 11, 2, 5, 0)

    def test_daily_bar_length_is_23_and_25_hours_on_transition_days(self):
        d1 = floor_to_timeframe(u(2026, 3, 9, 12, 0), "1d") - floor_to_timeframe(
            u(2026, 3, 8, 12, 0), "1d"
        )
        d2 = floor_to_timeframe(u(2026, 11, 2, 12, 0), "1d") - floor_to_timeframe(
            u(2026, 11, 1, 12, 0), "1d"
        )
        assert d1 == timedelta(hours=23)
        assert d2 == timedelta(hours=25)

    @pytest.mark.parametrize(
        "tf, ts, expected",
        [
            ("1m", u(2026, 3, 8, 6, 59, 59), u(2026, 3, 8, 6, 59)),
            ("5m", u(2026, 3, 8, 6, 59), u(2026, 3, 8, 6, 55)),
            ("15m", u(2026, 3, 8, 7, 14, 59), u(2026, 3, 8, 7, 0)),
            ("30m", u(2026, 11, 1, 6, 29), u(2026, 11, 1, 6, 0)),
            ("1h", u(2026, 11, 1, 5, 59), u(2026, 11, 1, 5, 0)),
            ("4h", u(2026, 11, 1, 6, 0), u(2026, 11, 1, 4, 0)),
            ("4h", u(2026, 3, 9, 3, 59), u(2026, 3, 9, 0, 0)),
        ],
    )
    def test_intraday_floors_follow_utc_wall_clock(self, tf, ts, expected):
        assert floor_to_timeframe(ts, tf) == expected

    def test_floor_is_idempotent_and_never_after_input(self):
        for tf in ("1m", "5m", "15m", "30m", "1h", "4h", "1d"):
            for ts in (u(2026, 3, 8, 7, 0), u(2026, 11, 1, 6, 0), u(2026, 10, 25, 1, 0)):
                f = floor_to_timeframe(ts, tf)
                assert f <= ts
                assert floor_to_timeframe(f, tf) == f

    def test_floor_naive_rejected_and_bad_timeframe_rejected(self):
        with pytest.raises(ValueError):
            floor_to_timeframe(datetime(2026, 3, 8), "1h")
        with pytest.raises(ValueError, match="bilinmeyen timeframe"):
            floor_to_timeframe(u(2026, 3, 8), "2h")


class TestTimeframes:
    def test_minutes_table(self):
        assert [timeframe_minutes(t) for t in ("1m", "5m", "15m", "30m", "1h", "4h", "1d")] == [
            1, 5, 15, 30, 60, 240, 1440,
        ]  # fmt: skip

    def test_delta(self):
        assert timeframe_delta("4h") == timedelta(hours=4)

    def test_unknown(self):
        with pytest.raises(ValueError, match="izinliler"):
            timeframe_minutes("1w")
        with pytest.raises(ValueError):
            timeframe_delta("")


class TestIsStale:
    ref = u(2026, 3, 9, 14, 0)

    def test_strictly_greater_than_threshold(self):
        assert not is_stale(self.ref - timedelta(seconds=5), 5.0, self.ref)
        assert is_stale(self.ref - timedelta(seconds=5, microseconds=1), 5.0, self.ref)

    def test_future_timestamp_not_stale(self):
        assert not is_stale(self.ref + timedelta(hours=1), 5.0, self.ref)

    def test_default_reference_is_now(self):
        assert is_stale(now_utc() - timedelta(seconds=60), 5.0)
        assert not is_stale(now_utc(), 5.0)

    def test_naive_inputs_rejected(self):
        with pytest.raises(ValueError):
            is_stale(datetime(2026, 3, 9), 5.0, self.ref)
        with pytest.raises(ValueError):
            is_stale(self.ref, 5.0, datetime(2026, 3, 9))

    def test_across_dst_jump_uses_absolute_time(self):
        before = u(2026, 3, 8, 6, 59)  # 01:59 EST
        after = u(2026, 3, 8, 7, 1)  # 03:01 EDT: wall clock +62 min, real +2 min
        assert not is_stale(before, 120.0, after)
        assert is_stale(before, 119.0, after)
