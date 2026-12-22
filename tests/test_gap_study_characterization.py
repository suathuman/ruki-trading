"""Characterization tests: src/analysis/gap_study.py (research module).

Off the live orchestrator import path: only scripts/run_gap_study.py uses it.
Complements tests/test_gap_study.py (builder + verdict basics).
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest

from src.analysis.gap_study import (
    SESSION_CLOSE_MIN,
    SESSION_OPEN_MIN,
    GapEvent,
    GapStudyResult,
    build_gap_events,
    build_placebo_gaps,
    compare,
    filing_time_distribution,
    filter_events,
    render_timing,
)
from src.data.news.edgar_historical import EventCalendar, Filing


def frame(n=60, start=datetime(2026, 1, 1, tzinfo=UTC), **over) -> pd.DataFrame:
    """Deterministic daily frame: close_i = 100 + i, open_i = close_i - 1, volume 1M."""
    closes = 100.0 + np.arange(n)
    df = pd.DataFrame(
        {
            "ts": [start + timedelta(days=i) for i in range(n)],
            "open": closes - 1.0,
            "high": closes + 1,
            "low": closes - 2,
            "close": closes,
            "volume": np.full(n, 1_000_000.0),
        }
    )
    for k, v in over.items():
        df[k] = v
    return df


def filing(day: date, hour: int | None, minute=0, items=("8.01",), ticker="T", tz=UTC) -> Filing:
    acc = None if hour is None else datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)
    return Filing(
        ticker, "1", "8-K", day, f"a-{day}-{hour}-{minute}", items=items, acceptance_datetime=acc
    )


def cal(*filings: Filing) -> EventCalendar:
    c = EventCalendar()
    c.add_many(list(filings))
    return c


def day_of(df: pd.DataFrame, i: int) -> date:
    return pd.Timestamp(df["ts"].iloc[i]).date()


def ev(gap=0.01, intra=0.0, d2=0.0, d5=0.0, vr=1.0, earnings=False, ticker="X") -> GapEvent:
    return GapEvent(
        ticker, date(2026, 1, 1), date(2026, 1, 2), gap, intra, d2, d5, vr, is_earnings=earnings
    )


# ---------------------------------------------------------------------------
# GapEvent
# ---------------------------------------------------------------------------


class TestGapEvent:
    def test_zero_gap_counts_as_up(self):
        assert ev(gap=0.0).gap_direction == 1

    def test_continuation_signs(self):
        up = ev(gap=0.02, intra=0.01, d5=-0.03)
        assert up.continuation_intraday == pytest.approx(
            0.01
        ) and up.continuation_day5 == pytest.approx(-0.03)
        down = ev(gap=-0.02, intra=0.01, d5=-0.03)
        assert down.continuation_intraday == pytest.approx(
            -0.01
        ) and down.continuation_day5 == pytest.approx(0.03)

    def test_frozen_defaults(self):
        e = ev()
        assert e.item_codes == () and e.is_earnings is False
        with pytest.raises(AttributeError):
            e.gap_pct = 1.0  # type: ignore[misc]


# ---------------------------------------------------------------------------
# GapStudyResult
# ---------------------------------------------------------------------------


class TestGapStudyResult:
    def test_stat_needs_two_finite_values(self):
        stat = GapStudyResult._stat
        assert stat([]) == {"mean": 0.0, "t": 0.0, "hit": 0.0, "n": 0, "median": 0.0}
        assert stat([1.0])["n"] == 1 and stat([1.0])["mean"] == 0.0
        assert stat([1.0, float("nan"), float("inf")])["n"] == 1  # non-finite dropped first

    def test_stat_values(self):
        s = GapStudyResult._stat([1.0, 2.0, 3.0, -1.0])
        arr = np.array([1.0, 2.0, 3.0, -1.0])
        assert (
            s["mean"] == pytest.approx(1.25)
            and s["median"] == pytest.approx(1.5)
            and s["hit"] == 0.75
        )
        assert s["t"] == pytest.approx(arr.mean() / (arr.std(ddof=1) / 2))
        assert s["n"] == 4

    def test_zero_variance_gives_zero_t_even_with_nonzero_mean(self):
        s = GapStudyResult._stat([0.01, 0.01, 0.01])
        assert s["mean"] == pytest.approx(0.01) and s["t"] == 0.0 and s["hit"] == 1.0

    def test_hit_is_strictly_positive(self):
        assert GapStudyResult._stat([0.0, 0.0, 1.0])["hit"] == pytest.approx(1 / 3)

    def test_gap_and_abs_gap(self):
        r = GapStudyResult("L", [ev(gap=0.02), ev(gap=-0.04)])
        assert (
            r.n == 2
            and r.gap()["mean"] == pytest.approx(-0.01)
            and r.abs_gap()["mean"] == pytest.approx(0.03)
        )

    def test_continuation_horizons(self):
        r = GapStudyResult(
            "L",
            [
                ev(gap=0.02, intra=0.01, d2=0.03, d5=0.05),
                ev(gap=-0.02, intra=-0.01, d2=-0.03, d5=-0.05),
            ],
        )
        for horizon in ("intraday", "day2", "day5"):
            assert r.continuation(horizon)["mean"] == pytest.approx(
                {"intraday": 0.01, "day2": 0.03, "day5": 0.05}[horizon]
            )

    def test_unknown_horizon_raises(self):
        with pytest.raises(KeyError):
            GapStudyResult("L", [ev()]).continuation("day10")

    def test_render_empty(self):
        assert GapStudyResult("Etiket").render() == "Etiket: olay yok"

    def test_render_layout_without_significance_marker(self):
        r = GapStudyResult("Etiket", [ev(gap=0.02, intra=0.01), ev(gap=-0.02, intra=-0.01)])
        lines = r.render().splitlines()
        assert lines[0] == "Etiket  (n=2)" and "ISLENEMEZ" in lines[1] and len(lines) == 5
        assert "T+1 acilis->kapanis" in lines[2] and "ANLAMLI" not in r.render()
        assert "ort %+0.000" in lines[1] and "|mutlak| %2.000" in lines[1]

    def _many(self, n, intra_mean, noise=0.001):
        rng = np.random.default_rng(1)
        return [ev(gap=0.01, intra=float(intra_mean + rng.normal(0, noise))) for _ in range(n)]

    def test_significance_marker_requires_n_30_and_t_above_2(self):
        assert "ANLAMLI DEVAM" in GapStudyResult("L", self._many(30, 0.01)).render()
        assert "ANLAMLI GERI ALIM" in GapStudyResult("L", self._many(30, -0.01)).render()
        assert "ANLAMLI" not in GapStudyResult("L", self._many(29, 0.01)).render()  # n < 30

    def test_marker_only_on_the_horizon_that_is_significant(self):
        r = GapStudyResult("L", self._many(40, 0.01))
        marked = [ln for ln in r.render().splitlines() if "ANLAMLI" in ln]
        assert len(marked) == 1 and "T+1 acilis->kapanis" in marked[0]


# ---------------------------------------------------------------------------
# filing_time_distribution / render_timing
# ---------------------------------------------------------------------------


class TestFilingTimeDistribution:
    D = date(2026, 6, 10)  # summer: 13:30-20:00 UTC is exactly the session

    def _dist(self, *filings):
        return filing_time_distribution(cal(*filings))

    def test_constants(self):
        assert SESSION_OPEN_MIN == 570 and SESSION_CLOSE_MIN == 960  # 09:30/16:00 ET

    @pytest.mark.parametrize(
        "h, m, bucket",
        [
            (13, 29, "acilis_oncesi"),
            (13, 30, "seans_ici"),
            (19, 59, "seans_ici"),
            (20, 0, "kapanis_sonrasi"),
            (23, 59, "kapanis_sonrasi"),
            (8, 0, "acilis_oncesi"),  # 04:00 ET
        ],
    )
    def test_bucket_boundaries_open_inclusive_close_exclusive(self, h, m, bucket):
        d = self._dist(filing(self.D, h, m))
        assert d[bucket] == 1 and d["toplam"] == 1

    def test_missing_timestamp_bucket_and_ratios(self):
        d = self._dist(
            filing(self.D, None), filing(self.D, 15), filing(self.D, 21), filing(self.D, 5)
        )
        assert (d["zamansiz"], d["seans_ici"], d["kapanis_sonrasi"], d["acilis_oncesi"]) == (
            1,
            1,
            1,
            1,
        )
        assert (
            d["toplam"] == 4
            and d["islem_yapilabilir_oran"] == 0.25
            and d["piyasa_kapali_oran"] == 0.5
        )

    def test_empty_calendar_total_is_one_to_avoid_zero_division(self):
        d = filing_time_distribution(EventCalendar())
        assert (
            d["toplam"] == 1
            and d["islem_yapilabilir_oran"] == 0.0
            and d["piyasa_kapali_oran"] == 0.0
        )

    def test_counts_every_ticker_and_day(self):
        d = self._dist(
            filing(self.D, 15, ticker="A"), filing(self.D + timedelta(days=1), 15, ticker="B")
        )
        assert d["seans_ici"] == 2

    def test_non_utc_aware_timestamp_is_converted_to_et(self):
        # 16:30 EDT == 20:30 UTC -> after close (previously mis-read as in-session).
        et = timezone(timedelta(hours=-4))
        assert self._dist(filing(self.D, 16, 30, tz=et))["kapanis_sonrasi"] == 1

    def test_naive_timestamp_is_treated_as_utc(self):
        f0 = filing(self.D, 15)
        f = dataclasses.replace(f0, acceptance_datetime=f0.acceptance_datetime.replace(tzinfo=None))
        assert self._dist(f)["seans_ici"] == 1

    def test_winter_filings_should_use_est_session_hours(self):
        winter = date(2026, 1, 15)
        d = self._dist(filing(winter, 20, 30), filing(winter, 13, 45))
        assert d["seans_ici"] == 1 and d["acilis_oncesi"] == 1

    @pytest.mark.parametrize(
        "h, m, bucket",
        [
            (14, 29, "acilis_oncesi"),
            (14, 30, "seans_ici"),
            (20, 59, "seans_ici"),
            (21, 0, "kapanis_sonrasi"),
        ],
    )
    def test_winter_boundaries_are_est(self, h, m, bucket):
        assert self._dist(filing(date(2026, 1, 15), h, m))[bucket] == 1


class TestRenderTiming:
    def test_report_text(self):
        d = filing_time_distribution(
            cal(
                filing(date(2026, 6, 10), 15),
                filing(date(2026, 6, 10), 21),
                filing(date(2026, 6, 10), 3),
            )
        )
        text = render_timing(d)
        assert "%33.3" in text and "Haberlerin %66.7'i PIYASA KAPALIYKEN" in text
        assert "zaman damgasi yok" not in text

    def test_untimed_line_only_when_present(self):
        d = filing_time_distribution(
            cal(filing(date(2026, 6, 10), None), filing(date(2026, 6, 10), 15))
        )
        assert "zaman damgasi yok           :      1" in render_timing(d)

    def test_thousands_separator(self):
        d = {
            "acilis_oncesi": 1500,
            "seans_ici": 0,
            "kapanis_sonrasi": 0,
            "zamansiz": 0,
            "toplam": 1500,
            "piyasa_kapali_oran": 1.0,
        }
        assert "1,500" in render_timing(d)


# ---------------------------------------------------------------------------
# build_gap_events
# ---------------------------------------------------------------------------


class TestBuildGapEvents:
    def test_exact_arithmetic_on_deterministic_frame(self):
        df = frame()
        i = 40
        (e,) = build_gap_events(cal(filing(day_of(df, i), 21)), {"T": df})
        assert (
            e.ticker == "T"
            and e.filing_date == day_of(df, i)
            and e.next_session == day_of(df, i + 1)
        )
        assert e.gap_pct == pytest.approx(
            df.open[i + 1] / df.close[i] - 1
        )  # 140/140 - 1 ... open = close-1
        assert e.intraday_pct == pytest.approx(df.close[i + 1] / df.open[i + 1] - 1)
        assert e.day2_pct == pytest.approx(df.close[i + 2] / df.close[i + 1] - 1)
        assert e.day5_pct == pytest.approx(df.close[i + 5] / df.close[i + 1] - 1)
        assert e.volume_ratio == pytest.approx(1.0)

    # frame() Ocak (EST, UTC-5): 15:00 ET = 20:00 UTC. 00:00 UTC = onceki gun 19:00 ET.
    @pytest.mark.parametrize(
        "hour, kept", [(18, False), (19, False), (20, True), (23, True), (0, True)]
    )
    def test_after_hours_threshold_is_hour_based_and_inclusive(self, hour, kept):
        df = frame()
        assert bool(build_gap_events(cal(filing(day_of(df, 30), hour)), {"T": df})) is kept

    def test_minute_inside_hour_18_is_still_excluded(self):
        df = frame()
        assert build_gap_events(cal(filing(day_of(df, 30), 18, 59)), {"T": df}) == []

    def test_custom_threshold(self):
        df = frame()
        c = cal(filing(day_of(df, 30), 16))  # 16 UTC = 11 ET (kis)
        assert build_gap_events(c, {"T": df}) == []
        assert len(build_gap_events(c, {"T": df}, after_hours_from_et_hour=11)) == 1
        # Eski parametre yaz-esdegeri cevrilir (UTC-4): 15 -> 11 ET.
        assert len(build_gap_events(c, {"T": df}, after_hours_from_utc_hour=15)) == 1

    def test_summer_threshold_unchanged(self):
        # Temmuz (EDT, UTC-4): 19:00 UTC = 15:00 ET -> eskisi gibi dahil; 18:59 haric.
        df = frame(start=datetime(2026, 6, 1, tzinfo=UTC))
        assert len(build_gap_events(cal(filing(day_of(df, 30), 19)), {"T": df})) == 1
        assert build_gap_events(cal(filing(day_of(df, 30), 18, 59)), {"T": df}) == []

    def test_latest_filing_of_the_day_decides(self):
        df = frame()
        d = day_of(df, 30)
        assert len(build_gap_events(cal(filing(d, 14), filing(d, 21)), {"T": df})) == 1

    def test_untimed_filing_ignored_but_timed_sibling_counts(self):
        df = frame()
        d = day_of(df, 30)
        assert len(build_gap_events(cal(filing(d, None), filing(d, 21)), {"T": df})) == 1

    def test_filter_fn_applied_before_timing(self):
        df = frame()
        d = day_of(df, 30)
        c = cal(filing(d, 21, items=("8.01",)), filing(d, 14, items=("2.02",)))
        only_early = build_gap_events(c, {"T": df}, filter_fn=lambda f: f.is_earnings)
        assert only_early == []
        only_late = build_gap_events(c, {"T": df}, filter_fn=lambda f: not f.is_earnings)
        assert len(only_late) == 1 and only_late[0].is_earnings is False

    def test_item_codes_and_earnings_flag_aggregate_over_selected(self):
        df = frame()
        d = day_of(df, 30)
        (e,) = build_gap_events(
            cal(filing(d, 21, items=("2.02", "9.01")), filing(d, 22, items=("8.01",))), {"T": df}
        )
        assert e.is_earnings and e.item_codes == ("2.02", "9.01", "8.01")

    def test_frame_length_threshold(self):
        small, ok = frame(29), frame(30)
        assert build_gap_events(cal(filing(day_of(small, 10), 21)), {"T": small}) == []
        assert len(build_gap_events(cal(filing(day_of(ok, 10), 21)), {"T": ok})) == 1

    def test_needs_five_bars_after_filing_day(self):
        df = frame(60)
        last_ok = len(df) - 6  # i + 5 == last index
        assert len(build_gap_events(cal(filing(day_of(df, last_ok), 21)), {"T": df})) == 1
        assert build_gap_events(cal(filing(day_of(df, last_ok + 1), 21)), {"T": df}) == []

    def test_unknown_ticker_none_frame_and_missing_day_skipped(self):
        df = frame()
        c = cal(filing(day_of(df, 30), 21))
        assert build_gap_events(c, {"OTHER": df}) == []
        assert build_gap_events(c, {"T": None}) == []
        assert build_gap_events(cal(filing(date(2030, 1, 1), 21)), {"T": df}) == []

    def test_non_positive_prices_skipped(self):
        df = frame()
        df.loc[30, "close"] = 0.0
        assert build_gap_events(cal(filing(day_of(df, 30), 21)), {"T": df}) == []
        df2 = frame()
        df2.loc[31, "open"] = 0.0
        assert build_gap_events(cal(filing(day_of(df2, 30), 21)), {"T": df2}) == []

    def test_nan_close_creates_event_with_nan_gap_which_stats_ignore(self):
        df = frame()
        df.loc[30, "close"] = np.nan
        (e,) = build_gap_events(cal(filing(day_of(df, 30), 21)), {"T": df})  # nan <= 0 is False
        assert np.isnan(e.gap_pct)
        assert GapStudyResult("L", [e, ev(), ev()]).gap()["n"] == 2

    def test_volume_ratio_uses_rolling_mean_including_the_event_day(self):
        df = frame()
        df.loc[31, "volume"] = 21_000_000.0  # next session spike
        (e,) = build_gap_events(cal(filing(day_of(df, 30), 21)), {"T": df})
        window = df.volume.iloc[12:32]  # 20-bar window ending AT i+1 (inclusive)
        assert e.volume_ratio == pytest.approx(21_000_000.0 / window.mean())
        assert e.volume_ratio < 21.0  # numerator is part of its own baseline

    def test_volume_ratio_defaults_to_one_when_baseline_is_zero_or_nan(self):
        df = frame(volume=0.0)
        (e,) = build_gap_events(cal(filing(day_of(df, 30), 21)), {"T": df})
        assert e.volume_ratio == 1.0

    def test_volume_ratio_min_periods_five(self):
        df = frame()
        (e,) = build_gap_events(cal(filing(day_of(df, 3), 21)), {"T": df})  # i+1 = 4 -> 5 bars
        assert e.volume_ratio == pytest.approx(1.0)
        (e0,) = build_gap_events(
            cal(filing(day_of(df, 2), 21)), {"T": df}
        )  # i+1 = 3 -> 4 bars -> NaN baseline
        assert e0.volume_ratio == 1.0

    def test_timezone_aware_ts_column_converted_to_utc_dates(self):
        et = timezone(timedelta(hours=-5))
        df = frame()
        df["ts"] = [t.astimezone(et) for t in df["ts"]]  # 19:00 previous day in ET
        d = date(2026, 1, 1) + timedelta(days=30)
        (e,) = build_gap_events(cal(filing(d, 21)), {"T": df})
        assert e.filing_date == d

    def test_multiple_tickers(self):
        df = frame()
        c = cal(filing(day_of(df, 30), 21, ticker="A"), filing(day_of(df, 31), 21, ticker="B"))
        got = build_gap_events(c, {"A": df, "B": df})
        assert sorted(e.ticker for e in got) == ["A", "B"]


# ---------------------------------------------------------------------------
# placebo / filter / compare
# ---------------------------------------------------------------------------


class TestPlacebo:
    def test_deterministic_for_seed_and_changes_with_seed(self):
        d = {"A": frame(120)}
        a = [(e.filing_date, e.gap_pct) for e in build_placebo_gaps(d)]
        assert a == [(e.filing_date, e.gap_pct) for e in build_placebo_gaps(d)]
        assert a != [(e.filing_date, e.gap_pct) for e in build_placebo_gaps(d, seed=24)]

    def test_short_or_missing_frames_skipped(self):
        assert build_placebo_gaps({"A": frame(59), "B": None}) == []
        assert build_placebo_gaps({"A": frame(60)}, volume_lookback=20) != []

    def test_sample_size_capped_by_n_per_symbol_and_available_range(self):
        assert len(build_placebo_gaps({"A": frame(300)}, n_per_symbol=7)) == 7
        # 60 bars, lookback 20: range(20, 54) -> 34 slots max
        assert len(build_placebo_gaps({"A": frame(60)}, n_per_symbol=500)) == 34

    def test_range_guard_when_lookback_too_large(self):
        assert build_placebo_gaps({"A": frame(60)}, volume_lookback=60) == []

    def test_indices_stay_inside_valid_window(self):
        df = frame(120)
        days = {day_of(df, i) for i in range(len(df))}
        evs = build_placebo_gaps({"A": df}, n_per_symbol=200)
        for e in evs:
            i = [day_of(df, k) for k in range(len(df))].index(e.filing_date)
            assert 20 <= i < len(df) - 6 and e.filing_date in days
            assert e.next_session == day_of(df, i + 1)
            assert e.day5_pct == pytest.approx(df.close[i + 5] / df.close[i + 1] - 1)

    def test_non_positive_prices_skipped(self):
        df = frame(120, close=0.0)
        assert build_placebo_gaps({"A": df}) == []

    def test_placebo_events_carry_no_item_metadata(self):
        (e, *_) = build_placebo_gaps({"A": frame(120)})
        assert e.item_codes == () and e.is_earnings is False

    def test_placebo_days_should_be_distinct_per_symbol(self):
        evs = build_placebo_gaps({"A": frame(120)})
        assert len({e.filing_date for e in evs}) == len(evs)


class TestFilterEvents:
    E = [
        ev(gap=0.05, vr=3.0, earnings=True),
        ev(gap=-0.02, vr=2.0, earnings=False),
        ev(gap=0.0, vr=0.5, earnings=False),
        ev(gap=-0.01, vr=1.0, earnings=True),
    ]

    def test_no_filters_returns_same_list_object(self):
        assert filter_events(self.E) is self.E

    def test_min_abs_gap_inclusive(self):
        assert [e.gap_pct for e in filter_events(self.E, min_abs_gap=0.02)] == [0.05, -0.02]

    def test_min_abs_gap_zero_is_disabled_not_filtering_zero_gaps(self):
        assert len(filter_events(self.E, min_abs_gap=0.0)) == 4

    def test_min_volume_ratio_inclusive_and_zero_disabled(self):
        assert [e.volume_ratio for e in filter_events(self.E, min_volume_ratio=2.0)] == [3.0, 2.0]
        assert len(filter_events(self.E, min_volume_ratio=0.0)) == 4

    def test_gap_direction(self):
        assert len(filter_events(self.E, gap_direction=1)) == 2  # includes the zero gap
        assert len(filter_events(self.E, gap_direction=-1)) == 2

    def test_earnings_true_false_none(self):
        assert len(filter_events(self.E, earnings_only=True)) == 2
        assert len(filter_events(self.E, earnings_only=False)) == 2
        assert len(filter_events(self.E, earnings_only=None)) == 4

    def test_filters_combine_with_and(self):
        out = filter_events(self.E, min_abs_gap=0.02, earnings_only=True, gap_direction=1)
        assert [e.gap_pct for e in out] == [0.05]

    def test_empty_input(self):
        assert filter_events([], min_abs_gap=0.1) == []


class TestCompare:
    def _res(self, mean, n=60, noise=0.002, seed=0):
        rng = np.random.default_rng(seed)
        return GapStudyResult(
            "r", [ev(gap=0.01, intra=float(mean + rng.normal(0, noise))) for _ in range(n)]
        )

    def test_verdict_three_ways(self):
        base = self._res(0.0, seed=1)
        assert "ISLENEBILIR OLAY ETKISI" in compare(self._res(0.01, seed=2), base)
        assert "TERS ETKI" in compare(self._res(-0.01, seed=3), base)
        assert "anlamsiz" in compare(self._res(0.0, seed=4), base)

    def test_threshold_is_strictly_greater_than_two(self):
        # Hand-built stats: e mean .02 t 2.0 ; p mean 0 t 0 -> se = 0.01, t = 2.0 exactly -> anlamsiz
        class R:
            def __init__(self, mean, t):
                self.s = {"mean": mean, "t": t, "n": 100}

            def continuation(self, h):
                return self.s

        assert "anlamsiz" in compare(R(0.02, 2.0), R(0.0, 0.0))
        assert "ISLENEBILIR" in compare(R(0.0201, 2.01), R(0.0, 0.0))

    def test_degenerate_inputs_are_anlamsiz_not_errors(self):
        assert "anlamsiz" in compare(GapStudyResult("e"), GapStudyResult("p"))
        one = GapStudyResult("e", [ev()])
        assert "anlamsiz" in compare(one, one)

    def test_report_line_format_and_horizon_arg(self):
        base = self._res(0.0, seed=1)
        line = compare(self._res(0.01, seed=2), base, horizon="day5")
        assert (
            line.startswith("  olay    %")
            and "plasebo %" in line
            and "FARK %" in line
            and "n=60" in line
        )

    def test_unknown_horizon(self):
        with pytest.raises(KeyError):
            compare(self._res(0.0), self._res(0.0), horizon="nope")

    def test_zero_se_when_both_constant_gives_zero_t(self):
        const = GapStudyResult("c", [ev(gap=0.01, intra=0.02)] * 5)
        assert "anlamsiz" in compare(const, GapStudyResult("p", [ev(gap=0.01, intra=0.0)] * 5))
