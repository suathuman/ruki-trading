"""Characterization tests: src/execution/venue_hours.py and src/core/types.py.

venue_hours is UTC-only by design: it has no holiday, half-day or DST
logic of its own (the broker's schedule is read as UTC wall time). The
DST tests below pin that behaviour explicitly.
"""

from __future__ import annotations

from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from src.config.schema import Regime
from src.core.types import Direction, MarketContext, Quote, Rationale, Signal
from src.execution.venue_hours import (
    TradingWindow,
    VenueHours,
    parse_opening_hours,
)
from tests.conftest import MID_SESSION, make_signal


def u(*args) -> datetime:
    return datetime(*args, tzinfo=UTC)


# ---------------------------------------------------------------------------
# venue_hours
# ---------------------------------------------------------------------------

CAPITAL = {
    "mon": ["21:00 - 00:00"],
    "tue": ["08:00 - 00:00"],
    "wed": ["08:00 - 00:00"],
    "thu": ["08:00 - 00:00"],
    "fri": ["08:00 - 21:00"],
    "sat": [],
    "sun": [],
    "zone": "UTC",
}


class TestWindowEdges:
    vh = parse_opening_hours(CAPITAL)

    def test_start_inclusive_end_exclusive_non_spanning(self):
        assert not self.vh.is_open(u(2026, 3, 6, 7, 59, 59))  # Fri
        assert self.vh.is_open(u(2026, 3, 6, 8, 0))
        assert self.vh.is_open(u(2026, 3, 6, 20, 59, 59))
        assert not self.vh.is_open(u(2026, 3, 6, 21, 0))

    def test_midnight_end_closes_exactly_at_next_day_00_00(self):
        assert self.vh.is_open(u(2026, 3, 3, 23, 59, 59))  # Tue
        # Wed 00:00 belongs to Wed's own window (starts 08:00): closed.
        assert not self.vh.is_open(u(2026, 3, 4, 0, 0))
        assert not self.vh.is_open(u(2026, 3, 4, 7, 59, 59))

    def test_monday_closed_until_21(self):
        assert not self.vh.is_open(u(2026, 3, 2, 20, 59, 59))
        assert self.vh.is_open(u(2026, 3, 2, 21, 0))

    def test_sunday_and_saturday_closed_all_day(self):
        for day in (7, 8):  # 2026-03-07 Sat, 03-08 Sun
            for hour in (0, 12, 23):
                assert not self.vh.is_open(u(2026, 3, day, hour, 30))

    def test_overnight_window_past_midnight(self):
        vh = parse_opening_hours({"mon": ["22:00 - 02:00"]})
        assert vh.is_open(u(2026, 3, 2, 22, 0))
        assert vh.is_open(u(2026, 3, 3, 1, 59, 59))  # spills into Tuesday
        assert not vh.is_open(u(2026, 3, 3, 2, 0))
        assert not vh.is_open(u(2026, 3, 2, 21, 59, 59))

    def test_sunday_overnight_wraps_to_monday_index(self):
        vh = parse_opening_hours({"sun": ["22:00 - 02:00"]})
        assert vh.is_open(u(2026, 3, 9, 1, 0))  # Monday 01:00 via (0-1)%7 == 6
        assert not vh.is_open(u(2026, 3, 9, 2, 0))

    def test_equal_start_end_is_treated_as_overnight(self):
        w = TradingWindow(weekday=0, start=time(8, 0), end=time(8, 0))
        assert w.spans_midnight
        vh = VenueHours((w,))
        assert vh.is_open(u(2026, 3, 2, 9, 0))
        assert vh.is_open(u(2026, 3, 3, 7, 59))
        assert not vh.is_open(u(2026, 3, 3, 8, 0))

    def test_multiple_windows_same_day(self):
        vh = parse_opening_hours({"wed": ["08:00 - 12:00", "13:00 - 17:00"]})
        assert vh.is_open(u(2026, 3, 4, 11, 59))
        assert not vh.is_open(u(2026, 3, 4, 12, 30))
        assert vh.is_open(u(2026, 3, 4, 13, 0))
        assert not vh.is_open(u(2026, 3, 4, 17, 0))


class TestHolidaysAndDstAreNotModelled:
    """No holiday/half-day/DST logic: schedule is applied as UTC wall time."""

    vh = parse_opening_hours(CAPITAL)

    def test_us_holiday_is_open_at_venue_when_weekday_window_matches(self):
        # 2026-11-26 Thursday (Thanksgiving, NYSE closed): venue module says open.
        assert self.vh.is_open(u(2026, 11, 26, 15, 0))

    def test_half_day_is_not_special(self):
        # 2026-11-27 half day closes 18:00 UTC, the venue stays open to 21:00 Fri.
        assert self.vh.is_open(u(2026, 11, 27, 19, 0))

    @pytest.mark.parametrize(
        "when",
        [u(2026, 3, 8, 6, 59), u(2026, 3, 8, 7, 0), u(2026, 3, 29, 0, 59), u(2026, 3, 29, 1, 0),
         u(2026, 10, 25, 0, 59), u(2026, 10, 25, 1, 0), u(2026, 11, 1, 5, 59), u(2026, 11, 1, 6, 0)],
    )  # fmt: skip
    def test_dst_instants_do_not_shift_utc_windows(self, when):
        vh = parse_opening_hours(
            {d: ["00:00 - 12:00"] for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}
        )
        assert vh.is_open(when) is (when.hour < 12)

    def test_utc_boundary_same_on_both_sides_of_us_dst(self):
        # Friday 08:00 UTC open on 03-06 (EST) and 03-13 (EDT) alike.
        for day in (6, 13):
            assert not self.vh.is_open(u(2026, 3, day, 7, 59))
            assert self.vh.is_open(u(2026, 3, day, 8, 0))

    def test_non_utc_aware_datetime_uses_its_own_wall_clock(self):
        # Contract says `when` must be UTC; a non-UTC aware value is NOT converted.
        et = datetime(2026, 3, 6, 4, 0, tzinfo=ZoneInfo("America/New_York"))  # 09:00 UTC Fri
        assert et.astimezone(UTC).hour == 9
        assert not self.vh.is_open(et)  # wall 04:00 < 08:00 -> closed, though UTC says open
        assert self.vh.is_open(et.astimezone(UTC))

    def test_naive_datetime_accepted(self):
        assert self.vh.is_open(datetime(2026, 3, 6, 9, 0))


class TestZoneIsIgnored:
    @pytest.mark.xfail(
        strict=True,
        reason=(
            "BUG: src/execution/venue_hours.py:158 parses payload['zone'] into "
            "VenueHours.zone but is_open()/_covers() never apply it; a non-UTC "
            "schedule is evaluated as UTC wall time."
        ),
    )
    def test_non_utc_zone_should_shift_the_window(self):
        vh = parse_opening_hours({"mon": ["09:30 - 16:00"], "zone": "America/New_York"})
        # Monday 2026-03-09, 09:45 UTC == 05:45 EDT -> outside 09:30-16:00 ET.
        assert not vh.is_open(u(2026, 3, 9, 9, 45))

    def test_zone_is_stored_verbatim(self):
        assert parse_opening_hours({"mon": ["09:30 - 16:00"], "zone": "America/New_York"}).zone == (
            "America/New_York"
        )
        assert parse_opening_hours({"mon": ["09:30 - 16:00"]}).zone == "UTC"
        assert parse_opening_hours({"mon": ["09:30 - 16:00"], "zone": ""}).zone == "UTC"


class TestParsing:
    @pytest.mark.parametrize("payload", [None, [], "mon", 5, {}])
    def test_non_dict_or_empty_gives_unknown_always_open(self, payload):
        vh = parse_opening_hours(payload)
        assert not vh.is_known
        assert vh.is_open(u(2026, 3, 8, 3, 0))  # Sunday 03:00 -> still "open"

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "closed",
            "08:00",
            "08:00 - 17:00 - 18:00",
            "25:00 - 26:00",
            "ab:cd - 10:00",
            "08:00 - ",
            " - 10:00",
        ],
    )
    def test_bad_ranges_are_dropped(self, raw):
        assert parse_opening_hours({"mon": [raw]}).windows == ()

    def test_em_dash_and_24_00_accepted(self):
        vh = parse_opening_hours({"tue": ["08:00 — 24:00"]})
        (w,) = vh.windows
        assert (w.start, w.end) == (time(8, 0), time(0, 0))

    def test_hour_only_time_accepted(self):
        (w,) = parse_opening_hours({"tue": ["8 - 17"]}).windows
        assert (w.start, w.end) == (time(8, 0), time(17, 0))

    def test_non_list_day_value_is_skipped(self):
        assert parse_opening_hours({"mon": "08:00 - 17:00", "tue": ["08:00 - 17:00"]}).windows == (
            TradingWindow(1, time(8, 0), time(17, 0)),
        )

    def test_all_days_closed_degrades_to_always_open(self):
        # Every day an empty list: no windows -> "unknown" -> permissive True.
        vh = parse_opening_hours({d: [] for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")})
        assert not vh.is_known
        assert vh.is_open(u(2026, 3, 8, 12, 0))

    def test_tuple_ranges_accepted(self):
        assert len(parse_opening_hours({"mon": ("08:00 - 09:00",)}).windows) == 1


class TestNextOpenAndDescribe:
    vh = parse_opening_hours(CAPITAL)

    def test_returns_when_already_open(self):
        t = u(2026, 3, 3, 10, 0)
        assert self.vh.next_open(t) == t

    def test_saturday_to_monday_21(self):
        assert self.vh.next_open(u(2026, 3, 7, 12, 0)) == u(2026, 3, 2 + 7, 21, 0)

    def test_steps_in_15_minute_grid_from_input(self):
        # Input off-grid: result is on input + k*15min, so it can overshoot the exact open.
        got = self.vh.next_open(u(2026, 3, 9, 20, 50))
        assert got == u(2026, 3, 9, 21, 5)  # true opening is 21:00

    def test_horizon_exhausted_returns_none(self):
        vh = parse_opening_hours({"mon": ["08:00 - 09:00"]})
        assert vh.next_open(u(2026, 3, 3, 0, 0), horizon_days=2) is None
        assert vh.next_open(u(2026, 3, 3, 0, 0), horizon_days=7) == u(2026, 3, 9, 8, 0)

    def test_describe_groups_by_day_in_order(self):
        text = parse_opening_hours(
            {"fri": ["08:00 - 21:00"], "mon": ["21:00 - 00:00", "01:00 - 02:00"]}
        ).describe()
        assert text == "Pzt 21:00-00:00,01:00-02:00  Cum 08:00-21:00"


# ---------------------------------------------------------------------------
# core/types
# ---------------------------------------------------------------------------


class TestRationale:
    @pytest.mark.parametrize("why, why_not", [("", "x"), ("   ", "x"), ("x", ""), ("x", " \n\t")])
    def test_blank_fields_rejected(self, why, why_not):
        with pytest.raises(ValueError, match="bos olamaz"):
            Rationale(why, why_not)

    def test_error_names_the_offending_field(self):
        with pytest.raises(ValueError, match="neden_calismali"):
            Rationale("", "x")
        with pytest.raises(ValueError, match="neden_yanilmis_olurum"):
            Rationale("x", "")

    def test_frozen(self):
        r = Rationale("a", "b")
        with pytest.raises(AttributeError):
            r.neden_calismali = "c"  # type: ignore[misc]


def _sig(**kw) -> Signal:
    base = dict(
        ticker="AAPL", direction=Direction.LONG, entry_price=100.0, stop_price=95.0, target_price=110.0,
        confidence=0.5, strategy="s", strategy_version="1", rationale=Rationale("a", "b"),
        ts=MID_SESSION, regime=Regime.TREND,
    )  # fmt: skip
    base.update(kw)
    return Signal(**base)


class TestSignalValidation:
    @pytest.mark.parametrize("conf", [0.0, 1.0, 0.5])
    def test_confidence_bounds_inclusive(self, conf):
        assert _sig(confidence=conf).confidence == conf

    @pytest.mark.parametrize("conf", [-1e-9, 1.0000001, -1, 2, float("nan")])
    def test_confidence_out_of_range_rejected(self, conf):
        with pytest.raises(ValueError, match="confidence"):
            _sig(confidence=conf)

    @pytest.mark.parametrize("field", ["entry_price", "stop_price", "target_price"])
    @pytest.mark.parametrize("value", [0.0, -1.0])
    def test_non_positive_prices_rejected(self, field, value):
        with pytest.raises(ValueError, match="pozitif"):
            _sig(**{field: value})

    @pytest.mark.parametrize("stop", [100.0, 100.01, 120.0])
    def test_long_stop_must_be_below_entry_exclusive(self, stop):
        with pytest.raises(ValueError, match="long sinyalde stop"):
            _sig(stop_price=stop)

    @pytest.mark.parametrize("target", [100.0, 99.99, 50.0])
    def test_long_target_must_be_above_entry_exclusive(self, target):
        with pytest.raises(ValueError, match="long sinyalde hedef"):
            _sig(target_price=target)

    @pytest.mark.parametrize("stop", [100.0, 99.0])
    def test_short_stop_must_be_above_entry_exclusive(self, stop):
        with pytest.raises(ValueError, match="short sinyalde stop"):
            _sig(direction=Direction.SHORT, stop_price=stop, target_price=90.0)

    @pytest.mark.parametrize("target", [100.0, 101.0])
    def test_short_target_must_be_below_entry_exclusive(self, target):
        with pytest.raises(ValueError, match="short sinyalde hedef"):
            _sig(direction=Direction.SHORT, stop_price=105.0, target_price=target)

    def test_smallest_valid_distances_accepted(self):
        assert _sig(stop_price=99.999999, target_price=100.000001).reward_risk == pytest.approx(
            1.0, rel=1e-3
        )
        s = _sig(direction=Direction.SHORT, stop_price=100.000001, target_price=99.999999)
        assert s.direction.sign == -1

    def test_derived_distances(self):
        s = _sig()
        assert s.stop_distance == 5.0 and s.target_distance == 10.0 and s.reward_risk == 2.0
        short = _sig(direction=Direction.SHORT, stop_price=104.0, target_price=88.0)
        assert short.stop_distance == 4.0 and short.reward_risk == 3.0

    def test_optional_fields_default_none(self):
        s = _sig()
        assert s.max_holding_days is None and s.expected_return_pct is None and s.trail_atr is None
        assert s.features == {}

    def test_features_default_not_shared_between_instances(self):
        a, b = _sig(), _sig()
        assert a.features is not b.features

    def test_frozen(self):
        with pytest.raises(AttributeError):
            _sig().entry_price = 1.0  # type: ignore[misc]

    def test_direction_sign(self):
        assert Direction.LONG.sign == 1 and Direction.SHORT.sign == -1

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "BUG: src/core/types.py:127 `x <= 0` is False for NaN, and the stop/target "
            "side checks (:132-:140) are NaN-safe-False too, so Signal(entry_price=nan, ...) "
            "is constructed. RiskEngine alone then APPROVES it with a NaN size "
            "(verified); on the live path the cost filter rejects it first "
            "(cost/filter.py: ratio=nan -> passed=False), so defense-in-depth only."
        ),
    )
    @pytest.mark.parametrize("field", ["entry_price", "stop_price", "target_price"])
    def test_nan_prices_should_be_rejected(self, field):
        with pytest.raises(ValueError):
            _sig(**{field: float("nan")})


class TestMarketContextAndQuote:
    def _ctx(self, **vals) -> MarketContext:
        return MarketContext(
            ticker="AAPL",
            ts=MID_SESSION,
            decision=pd.Series(vals, dtype=object),
            regime=Regime.TREND,
        )

    def test_feature_missing_none_nan_use_default(self):
        ctx = self._ctx(a=1.5, b=None, c=float("nan"))
        assert ctx.feature("a") == 1.5
        assert ctx.feature("b") is None and ctx.feature("b", 7.0) == 7.0
        assert ctx.feature("c") is None
        assert ctx.feature("zzz", -1.0) == -1.0

    def test_feature_coerces_to_float(self):
        assert isinstance(self._ctx(a=3).feature("a"), float)

    def test_has_requires_all(self):
        ctx = self._ctx(a=1.0, b=float("nan"))
        assert ctx.has("a") and not ctx.has("a", "b") and not ctx.has("zzz")
        assert ctx.has()  # vacuous truth

    def test_defaults(self):
        ctx = self._ctx()
        assert ctx.reference_price == 0.0 and ctx.news_score == 0.0 and ctx.history is None
        assert ctx.extras == {} and ctx.sector is None

    def test_quote_math(self):
        q = Quote("AAPL", 99.0, 101.0, MID_SESSION)
        assert q.mid == 100.0 and q.spread == 2.0 and q.spread_pct == pytest.approx(0.02)

    def test_quote_zero_mid_gives_inf_spread_pct(self):
        assert Quote("X", 0.0, 0.0, MID_SESSION).spread_pct == float("inf")

    def test_crossed_quote_is_not_validated(self):
        q = Quote("X", 101.0, 99.0, MID_SESSION)
        assert q.spread == -2.0 and q.spread_pct < 0


def test_make_signal_helper_still_valid():
    assert make_signal().reward_risk == 2.0
