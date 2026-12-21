"""Characterization tests for src/data/quality.py (tick + candle checks, heartbeat)."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta, timezone

import pandas as pd
import pytest

from src.data import quality as q
from src.data.quality import FeedHeartbeat, QualityReport, check_candles, check_tick

REF = datetime(2026, 3, 3, 16, 0, tzinfo=UTC)


def _bars(n=5, start=datetime(2026, 3, 2, 14, 30, tzinfo=UTC), step=timedelta(minutes=5)):
    rows = []
    for i in range(n):
        px = 100.0 + i * 0.1
        rows.append(
            {
                "ts": start + step * i,
                "open": px,
                "high": px + 0.5,
                "low": px - 0.5,
                "close": px + 0.1,
                "volume": 1000.0 + i,
            }
        )
    return pd.DataFrame(rows)


# --- QualityReport -------------------------------------------------------


def test_report_clean_str_and_tradable():
    r = QualityReport("AAPL", "5m")
    assert r.is_tradable and r.is_usable_for_indicators
    assert str(r) == "AAPL/5m: temiz"


def test_report_zero_volume_alone_does_not_block():
    r = QualityReport("AAPL", "5m", [q.ZERO_VOLUME])
    assert r.is_tradable
    assert "zero_volume" in str(r)


@pytest.mark.parametrize(
    "issue",
    [
        q.STALE,
        q.PRICE_OUTLIER,
        q.BAD_OHLC,
        q.CANDLE_GAP,
        q.NON_POSITIVE_PRICE,
        q.DUPLICATE_TIMESTAMP,
        q.UNSORTED,
        q.FEED_HEARTBEAT_LOST,
    ],
)
def test_report_any_other_issue_blocks_trading(issue):
    assert not QualityReport("X", "1m", [issue]).is_tradable


def test_indicator_usability_only_cares_about_structural_issues():
    assert QualityReport("X", "1m", [q.STALE, q.PRICE_OUTLIER]).is_usable_for_indicators
    for issue in (q.CANDLE_GAP, q.BAD_OHLC, q.DUPLICATE_TIMESTAMP, q.UNSORTED):
        assert not QualityReport("X", "1m", [issue]).is_usable_for_indicators


# --- check_tick ----------------------------------------------------------


def test_tick_clean():
    r = check_tick("AAPL", REF - timedelta(seconds=2), 101.0, 100.0, 10, 0.3, reference=REF)
    assert r.issues == [] and r.timeframe == "tick"


def test_tick_stale_reports_age():
    r = check_tick("AAPL", REF - timedelta(seconds=60), 100.0, 100.0, 10, 0.3, reference=REF)
    assert r.issues == [q.STALE]
    assert r.details["age_seconds"] == 60.0


def test_tick_staleness_boundary_is_strictly_greater():
    r = check_tick("AAPL", REF - timedelta(seconds=10), 100.0, None, 10, 0.3, reference=REF)
    assert q.STALE not in r.issues


def test_tick_stale_without_reference_uses_now():
    old = datetime.now(UTC) - timedelta(hours=1)
    r = check_tick("AAPL", old, 100.0, None, 10, 0.3)
    assert r.issues == [q.STALE]
    assert r.details["age_seconds"] == "reference=now"


@pytest.mark.parametrize("price", [0.0, -1.0])
def test_tick_non_positive(price):
    r = check_tick("AAPL", REF, price, 100.0, 10, 0.3, reference=REF)
    assert q.NON_POSITIVE_PRICE in r.issues
    # no outlier computed for non-positive price
    assert q.PRICE_OUTLIER not in r.issues
    assert r.details["price"] == price


def test_tick_outlier_deviation_and_boundary():
    r = check_tick("AAPL", REF, 140.0, 100.0, 10, 0.3, reference=REF)
    assert r.issues == [q.PRICE_OUTLIER]
    assert r.details["deviation_pct"] == 0.4
    # exactly at threshold is not an outlier (strict >)
    r2 = check_tick("AAPL", REF, 130.0, 100.0, 10, 0.3, reference=REF)
    assert r2.issues == []


def test_tick_outlier_skipped_without_previous_close():
    assert check_tick("A", REF, 1000.0, None, 10, 0.3, reference=REF).issues == []
    assert check_tick("A", REF, 1000.0, 0.0, 10, 0.3, reference=REF).issues == []


def test_tick_naive_timestamp_rejected():
    with pytest.raises(ValueError):
        check_tick("A", datetime(2026, 3, 3, 16, 0), 100.0, None, 10, 0.3, reference=REF)


def test_tick_non_utc_aware_timestamp_normalised():
    zurich = timezone(timedelta(hours=1))
    ts = (REF - timedelta(seconds=5)).astimezone(zurich)
    r = check_tick("A", ts, 100.0, None, 10, 0.3, reference=REF)
    assert r.issues == []


def test_tick_future_timestamp_is_not_stale():
    """Characterization: clock-skewed future ticks are accepted (negative age)."""
    r = check_tick("A", REF + timedelta(hours=1), 100.0, None, 10, 0.3, reference=REF)
    assert r.issues == []


@pytest.mark.xfail(
    strict=True,
    reason="BUG: src/data/quality.py:81,92 NaN price passes every check "
    "(NaN <= 0 and NaN > pct are False) -> report is tradable",
)
def test_tick_nan_price_must_not_be_tradable():
    r = check_tick("A", REF, float("nan"), 100.0, 10, 0.3, reference=REF)
    assert not r.is_tradable


# --- check_candles -------------------------------------------------------


def test_candles_clean():
    r = check_candles(_bars(), "AAPL", "5m", expect_continuous=True)
    assert r.issues == [] and r.is_tradable


def test_candles_missing_columns_raises():
    with pytest.raises(ValueError, match="eksik sutunlar"):
        check_candles(_bars().drop(columns=["volume"]), "A", "5m")


def test_candles_empty_is_gap():
    r = check_candles(_bars().iloc[0:0], "A", "5m")
    assert r.issues == [q.CANDLE_GAP] and not r.is_usable_for_indicators


def test_candles_duplicates_and_unsorted():
    df = _bars()
    df = pd.concat([df, df.iloc[[1]]], ignore_index=True)  # duplicate ts at the end -> unsorted too
    r = check_candles(df, "A", "5m")
    assert q.DUPLICATE_TIMESTAMP in r.issues
    assert q.UNSORTED in r.issues
    assert r.details["duplicates"] == 1


def test_candles_unsorted_only():
    df = _bars().iloc[::-1].reset_index(drop=True)
    r = check_candles(df, "A", "5m")
    assert r.issues == [q.UNSORTED]


def test_candles_bad_ohlc_counts_rows():
    df = _bars()
    df.loc[1, "high"] = df.loc[1, "low"] - 1  # high < low
    df.loc[3, "open"] = df.loc[3, "high"] + 1  # high < open
    r = check_candles(df, "A", "5m")
    assert q.BAD_OHLC in r.issues
    assert r.details["bad_ohlc_rows"] == 2
    assert not r.is_usable_for_indicators


def test_candles_non_positive_price():
    df = _bars()
    df.loc[2, "low"] = 0.0
    r = check_candles(df, "A", "5m")
    assert q.NON_POSITIVE_PRICE in r.issues and not r.is_tradable


def test_candles_zero_volume_flagged_but_tradable():
    df = _bars()
    df.loc[[0, 4], "volume"] = 0
    r = check_candles(df, "A", "5m")
    assert r.issues == [q.ZERO_VOLUME]
    assert r.details["zero_volume_bars"] == 2
    assert r.is_tradable


def test_candles_gap_detected_only_when_continuous_expected():
    df = _bars(6)
    df = df.drop(index=[3]).reset_index(drop=True)  # 10 min hole in 5m series
    assert check_candles(df, "A", "5m").issues == []
    r = check_candles(df, "A", "5m", expect_continuous=True)
    assert r.issues == [q.CANDLE_GAP]
    assert r.details["gap_count"] == 1
    assert r.details["largest_gap"] == "0 days 00:10:00"


def test_candles_gap_threshold_is_1_5x():
    # one missing bar -> delta == 2x expected -> gap; 1.4x jitter is tolerated
    df = _bars(3)
    df.loc[2, "ts"] = df.loc[1, "ts"] + timedelta(minutes=7)  # 1.4x
    assert check_candles(df, "A", "5m", expect_continuous=True).issues == []


def test_candles_hourly_series_across_us_dst_is_continuous_in_utc():
    # US DST starts 2026-03-08 07:00Z. UTC hourly bars must not look like gap/dup.
    start = datetime(2026, 3, 8, 3, 0, tzinfo=UTC)
    df = _bars(8, start=start, step=timedelta(hours=1))
    assert check_candles(df, "A", "1h", expect_continuous=True).issues == []


def test_candles_daily_et_midnight_across_dst_weekend_is_gap_only_when_continuous():
    # Daily bars stamped at ET midnight: 05:00Z before DST, 04:00Z after -> 23h step.
    ts = [
        datetime(2026, 3, 6, 5, 0, tzinfo=UTC),
        datetime(2026, 3, 7, 5, 0, tzinfo=UTC),
        datetime(2026, 3, 9, 4, 0, tzinfo=UTC),  # Mon after DST (skips weekend)
    ]
    df = _bars(3)
    df["ts"] = ts
    r = check_candles(df, "A", "1d", expect_continuous=True)
    assert r.issues == [q.CANDLE_GAP]  # 47h > 1.5d: weekend counts as gap when continuous
    assert check_candles(df, "A", "1d").issues == []


def test_candles_split_like_jump_flagged_as_outlier():
    df = _bars(6)
    df.loc[3:, ["open", "high", "low", "close"]] = df.loc[3:, ["open", "high", "low", "close"]] / 2
    r = check_candles(df, "A", "5m")
    assert q.PRICE_OUTLIER in r.issues
    assert r.details["outlier_bars"] == 1
    assert 0.45 < r.details["max_jump_pct"] < 0.55


def test_candles_outlier_threshold_configurable():
    df = _bars(4)
    df.loc[2:, "close"] = df.loc[2:, "close"] * 1.1
    df.loc[2:, "high"] = df.loc[2:, "high"] * 1.1
    assert check_candles(df, "A", "5m").issues == []
    assert q.PRICE_OUTLIER in check_candles(df, "A", "5m", max_deviation_pct=0.05).issues


def test_candles_single_row_no_gap_or_outlier_logic():
    r = check_candles(_bars(1), "A", "5m", expect_continuous=True)
    assert r.issues == []


def test_candles_unknown_timeframe_with_continuous_raises():
    with pytest.raises(ValueError, match="bilinmeyen timeframe"):
        check_candles(_bars(), "A", "7m", expect_continuous=True)


def test_candles_accepts_non_utc_aware_timestamps_as_same_instants():
    df = _bars()
    df["ts"] = df["ts"].dt.tz_convert("Europe/Zurich")
    assert check_candles(df, "A", "5m", expect_continuous=True).issues == []


def test_candles_naive_timestamps_are_silently_treated_as_utc():
    """Characterization: unlike timeutils.ensure_utc, naive ts are not rejected here."""
    df = _bars()
    df["ts"] = df["ts"].dt.tz_localize(None)
    assert check_candles(df, "A", "5m", expect_continuous=True).issues == []


@pytest.mark.xfail(
    strict=True,
    reason="BUG: src/data/quality.py:135-146 NaN OHLC values compare False in every "
    "bad-OHLC / non-positive test, so a row of NaN prices is reported clean and tradable (historical._normalise drops NaN rows upstream, so this only bites frames that bypass it)",
)
def test_candles_nan_prices_must_be_flagged():
    df = _bars()
    df.loc[2, ["open", "high", "low", "close"]] = math.nan
    r = check_candles(df, "A", "5m")
    assert not r.is_tradable


# --- FeedHeartbeat -------------------------------------------------------


def test_heartbeat_never_beaten_is_dead_and_infinitely_silent():
    hb = FeedHeartbeat("alpaca", 30)
    assert not hb.is_alive(REF)
    assert hb.silence_seconds(REF) == float("inf")


def test_heartbeat_alive_then_lost():
    hb = FeedHeartbeat("alpaca", 30)
    hb.beat(REF)
    assert hb.is_alive(REF + timedelta(seconds=30))
    assert not hb.is_alive(REF + timedelta(seconds=31))
    assert hb.silence_seconds(REF + timedelta(seconds=12)) == 12.0


def test_heartbeat_beat_normalises_tz_and_defaults_to_now():
    hb = FeedHeartbeat("x", 30)
    hb.beat(REF.astimezone(timezone(timedelta(hours=-5))))
    assert hb.last_message_at == REF and hb.last_message_at.utcoffset() == timedelta(0)
    hb.beat()
    assert abs((datetime.now(UTC) - hb.last_message_at).total_seconds()) < 5
    assert hb.is_alive()
    assert hb.silence_seconds() < 5


def test_heartbeat_rejects_naive_beat():
    with pytest.raises(ValueError):
        FeedHeartbeat("x", 30).beat(datetime(2026, 3, 3, 16, 0))
