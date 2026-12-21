"""Characterization tests for src/data/historical.py (provider payloads, fallback, upsert)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.data import historical as hist
from src.data.historical import (
    CANDLE_COLUMNS,
    DataSourceError,
    FetchResult,
    _normalise,
    clamp_end_for_free_sip,
    fetch_alpaca,
    fetch_candles,
    fetch_yfinance,
    load_candles,
    store_candles,
)
from src.db.models import Base, Candle

NOW = datetime(2026, 3, 3, 16, 0, tzinfo=UTC)
ENV = {"ALPACA_API_KEY": "k", "ALPACA_API_SECRET": "s"}


def _frame(
    n=3, start=datetime(2026, 3, 2, 14, 30, tzinfo=UTC), step=timedelta(minutes=5), base=100.0
):
    return pd.DataFrame(
        {
            "ts": [start + step * i for i in range(n)],
            "open": [base + i for i in range(n)],
            "high": [base + i + 1 for i in range(n)],
            "low": [base + i - 1 for i in range(n)],
            "close": [base + i + 0.5 for i in range(n)],
            "volume": [1000.0 + i for i in range(n)],
        }
    )


# --- clamp_end_for_free_sip ---------------------------------------------


def test_clamp_pulls_recent_end_back_16_minutes():
    assert clamp_end_for_free_sip(NOW, reference=NOW) == NOW - timedelta(minutes=16)


def test_clamp_leaves_old_end_alone():
    old = NOW - timedelta(days=3)
    assert clamp_end_for_free_sip(old, reference=NOW) == old


def test_clamp_boundary_exactly_16_minutes_is_kept():
    edge = NOW - timedelta(minutes=16)
    assert clamp_end_for_free_sip(edge, reference=NOW) == edge
    assert clamp_end_for_free_sip(edge + timedelta(seconds=1), reference=NOW) == edge


def test_clamp_normalises_timezone_and_rejects_naive():
    zurich_end = (NOW - timedelta(days=1)).astimezone(timedelta_tz(1))
    assert clamp_end_for_free_sip(zurich_end, reference=NOW).utcoffset() == timedelta(0)
    with pytest.raises(ValueError):
        clamp_end_for_free_sip(datetime(2026, 3, 1), reference=NOW)


def timedelta_tz(hours):
    from datetime import timezone

    return timezone(timedelta(hours=hours))


# --- _normalise ----------------------------------------------------------


def test_normalise_empty_and_none_return_typed_empty_frame():
    for empty in (None, pd.DataFrame()):
        out = _normalise(empty, "A")
        assert list(out.columns) == CANDLE_COLUMNS and out.empty
        assert str(out["ts"].dtype) == "datetime64[ns, UTC]"


def test_normalise_sorts_dedups_keep_last_and_drops_nan():
    df = _frame(4)
    df = pd.concat(
        [df.iloc[[2]].assign(close=999.0), df.iloc[[0, 1, 3]], df.iloc[[2]].assign(close=42.0)]
    )
    df.loc[df.index[1], "volume"] = None  # NaN volume on the 14:30 bar -> dropped
    out = _normalise(df, "A")
    assert out["ts"].is_monotonic_increasing and out["ts"].is_unique
    assert 42.0 in out["close"].values and 999.0 not in out["close"].values  # last duplicate wins
    assert len(out) == 3  # 4 unique timestamps minus the NaN-volume row


def test_normalise_accepts_provider_column_aliases_and_case():
    raw = _frame(2).rename(
        columns={
            "ts": "Datetime",
            "open": "Open",
            "close": "Close",
            "high": "HIGH",
            "low": "Low",
            "volume": "Volume",
        }
    )
    out = _normalise(raw, "A")
    assert list(out.columns) == CANDLE_COLUMNS and len(out) == 2
    for alias in ("date", "timestamp"):
        assert (
            list(_normalise(_frame(2).rename(columns={"ts": alias}), "A").columns) == CANDLE_COLUMNS
        )


def test_normalise_uses_index_when_no_ts_column():
    df = _frame(3).set_index("ts")
    out = _normalise(df, "A")
    assert len(out) == 3 and out["ts"].iloc[0] == datetime(2026, 3, 2, 14, 30, tzinfo=UTC)


def test_normalise_unnamed_index_branch():
    df = _frame(3).set_index("ts")
    df.index.name = None
    assert len(_normalise(df, "A")) == 3


def test_normalise_missing_column_raises_data_source_error():
    with pytest.raises(DataSourceError, match="eksik sutun"):
        _normalise(_frame(2).drop(columns=["high"]), "ZZZ")


def test_normalise_converts_local_tz_to_utc_and_coerces_strings():
    df = _frame(2)
    df["ts"] = df["ts"].dt.tz_convert("America/New_York")
    df["close"] = df["close"].astype(str)
    out = _normalise(df, "A")
    assert str(out["ts"].dt.tz) == "UTC"
    assert out["ts"].iloc[0].hour == 14 and out["close"].dtype == "float64"


def test_normalise_unparseable_numeric_rows_are_dropped():
    df = _frame(3).astype({"close": object})
    df.loc[1, "close"] = "n/a"
    assert len(_normalise(df, "A")) == 2


def test_normalise_naive_ts_silently_interpreted_as_utc():
    """Characterization: naive provider timestamps are assumed UTC (no rejection here)."""
    df = _frame(2)
    df["ts"] = df["ts"].dt.tz_localize(None)
    assert _normalise(df, "A")["ts"].iloc[0] == datetime(2026, 3, 2, 14, 30, tzinfo=UTC)


def test_normalise_does_not_mutate_input():
    df = _frame(3)
    snapshot = df.copy()
    _normalise(df, "A")
    pd.testing.assert_frame_equal(df, snapshot)


# --- fetch_yfinance ------------------------------------------------------


def _yf_download(frame, capture):
    def download(**kwargs):
        capture.update(kwargs)
        return frame

    return download


def test_yfinance_intraday_multiindex_tz_index_to_utc_and_window_filter(monkeypatch):
    idx = pd.DatetimeIndex(
        [datetime(2026, 3, 2, 9, 30), datetime(2026, 3, 2, 9, 35), datetime(2026, 3, 2, 9, 40)],
        tz="America/New_York",
        name="Datetime",
    )
    cols = pd.MultiIndex.from_product([["Open", "High", "Low", "Close", "Volume"], ["AAPL"]])
    raw = pd.DataFrame([[1, 2, 0.5, 1.5, 10]] * 3, index=idx, columns=cols, dtype=float)
    seen = {}
    monkeypatch.setattr("yfinance.download", _yf_download(raw, seen))
    start = datetime(2026, 3, 2, 14, 35, tzinfo=UTC)  # 09:35 ET == bar #2 (EST in early March)
    end = datetime(2026, 3, 2, 14, 40, tzinfo=UTC)
    out = fetch_yfinance("AAPL", "5m", start, end, prepost=True)
    assert list(out["ts"]) == [start, end]  # inclusive window, converted ET -> UTC
    assert seen["interval"] == "5m" and seen["auto_adjust"] is True and seen["prepost"] is True
    assert seen["start"] == date(2026, 3, 2) and seen["end"] == date(2026, 3, 3)  # end + 1 day
    assert seen["threads"] is False and seen["progress"] is False


def test_yfinance_dst_gap_bars_stay_distinct_in_utc(monkeypatch):
    # Day of US spring-forward 2026-03-08: 09:30 ET is 13:30Z (EDT) vs 14:30Z the day before.
    idx = pd.DatetimeIndex(
        [datetime(2026, 3, 6, 9, 30), datetime(2026, 3, 9, 9, 30)],
        tz="America/New_York",
        name="Datetime",
    )
    raw = pd.DataFrame(
        {
            "Open": [1.0, 1],
            "High": [2.0, 2],
            "Low": [0.5, 0.5],
            "Close": [1.5, 1.5],
            "Volume": [1.0, 1],
        },
        index=idx,
    )
    monkeypatch.setattr("yfinance.download", _yf_download(raw, {}))
    out = fetch_yfinance(
        "A", "1d", datetime(2026, 3, 1, tzinfo=UTC), datetime(2026, 3, 31, tzinfo=UTC)
    )
    assert [t.hour for t in out["ts"]] == [14, 13]


def test_yfinance_daily_naive_date_index_is_midnight_utc(monkeypatch):
    idx = pd.DatetimeIndex(["2026-03-02", "2026-03-03"], name="Date")
    raw = pd.DataFrame(
        {
            "Open": [1.0, 1],
            "High": [2.0, 2],
            "Low": [0.5, 0.5],
            "Close": [1.5, 1.5],
            "Volume": [1.0, 1],
        },
        index=idx,
    )
    monkeypatch.setattr("yfinance.download", _yf_download(raw, {}))
    out = fetch_yfinance(
        "A", "1d", datetime(2026, 3, 2, tzinfo=UTC), datetime(2026, 3, 3, 12, tzinfo=UTC)
    )
    assert list(out["ts"]) == [datetime(2026, 3, 2, tzinfo=UTC), datetime(2026, 3, 3, tzinfo=UTC)]


def test_yfinance_adj_close_fallback_and_window_excludes_outside(monkeypatch):
    idx = pd.DatetimeIndex(["2026-03-01", "2026-03-02", "2026-03-10"], name="Date")
    raw = pd.DataFrame(
        {
            "Open": [1.0] * 3,
            "High": [2.0] * 3,
            "Low": [0.5] * 3,
            "Adj Close": [1.5] * 3,
            "Volume": [1.0] * 3,
        },
        index=idx,
    )
    monkeypatch.setattr("yfinance.download", _yf_download(raw, {}))
    out = fetch_yfinance(
        "A", "1d", datetime(2026, 3, 2, tzinfo=UTC), datetime(2026, 3, 5, tzinfo=UTC)
    )
    assert list(out["ts"]) == [datetime(2026, 3, 2, tzinfo=UTC)]
    assert out["close"].iloc[0] == 1.5


@pytest.mark.parametrize("raw", [None, pd.DataFrame()])
def test_yfinance_empty_download_returns_empty_frame(monkeypatch, raw):
    monkeypatch.setattr("yfinance.download", _yf_download(raw, {}))
    out = fetch_yfinance("A", "1d", NOW - timedelta(days=5), NOW)
    assert out.empty and list(out.columns) == CANDLE_COLUMNS


def test_yfinance_unsupported_timeframe_and_naive_start():
    with pytest.raises(ValueError, match="desteklemiyor"):
        fetch_yfinance("A", "4h", NOW - timedelta(days=1), NOW)


def test_yfinance_naive_datetimes_rejected(monkeypatch):
    monkeypatch.setattr("yfinance.download", _yf_download(pd.DataFrame(), {}))
    with pytest.raises(ValueError):
        fetch_yfinance("A", "1d", datetime(2026, 3, 1), NOW)


# --- alpaca --------------------------------------------------------------


class Resp:
    def __init__(self, status=200, data=None, text=""):
        self.status_code, self._data, self.text = status, data, text

    def json(self):
        return self._data


class Http:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(
            {"url": url, "params": dict(params), "headers": headers, "timeout": timeout}
        )
        return self.responses.pop(0)


def _bar(ts, px=100.0):
    return {"t": ts, "o": px, "h": px + 1, "l": px - 1, "c": px + 0.5, "v": 1000}


def test_alpaca_credentials_helper():
    assert hist.alpaca_credentials({}) is None
    assert hist.alpaca_credentials({"ALPACA_API_KEY": "k"}) is None
    assert hist.alpaca_credentials(ENV) == ("k", "s")


def test_alpaca_credentials_default_reads_process_env(monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY", "a")
    monkeypatch.setenv("ALPACA_API_SECRET", "b")
    assert hist.alpaca_credentials() == ("a", "b")


def test_alpaca_requires_credentials_and_supported_timeframe():
    with pytest.raises(DataSourceError, match="tanimli degil"):
        fetch_alpaca("A", "1d", NOW - timedelta(days=9), NOW - timedelta(days=8), env={})
    with pytest.raises(ValueError, match="desteklemiyor"):
        fetch_alpaca("A", "30m", NOW - timedelta(days=9), NOW - timedelta(days=8), env=ENV)


def test_alpaca_pagination_params_and_normalised_output():
    page1 = {
        "bars": {"AAPL": [_bar("2026-03-02T14:35:00Z"), _bar("2026-03-02T14:30:00Z")]},
        "next_page_token": "tok",
    }
    page2 = {
        "bars": {"AAPL": [_bar("2026-03-02T14:40:00Z"), _bar("2026-03-02T14:30:00Z", 200.0)]},
        "next_page_token": None,
    }
    http = Http([Resp(data=page1), Resp(data=page2)])
    start, end = datetime(2026, 3, 2, 14, 0, tzinfo=UTC), datetime(2026, 3, 2, 15, 0, tzinfo=UTC)
    out = fetch_alpaca("AAPL", "5m", start, end, feed="iex", session=http, env=ENV)
    assert len(http.calls) == 2 and "page_token" not in http.calls[0]["params"]
    assert http.calls[1]["params"]["page_token"] == "tok"
    p = http.calls[0]["params"]
    assert (p["timeframe"], p["feed"], p["adjustment"], p["limit"]) == ("5Min", "iex", "all", 10000)
    assert p["start"] == "2026-03-02T14:00:00Z" and p["end"] == "2026-03-02T15:00:00Z"
    assert http.calls[0]["headers"] == {"APCA-API-KEY-ID": "k", "APCA-API-SECRET-KEY": "s"}
    assert list(out["ts"]) == [datetime(2026, 3, 2, 14, m, tzinfo=UTC) for m in (30, 35, 40)]
    assert (
        out["open"].iloc[0] == 200.0
    )  # duplicate across pages: later page wins (idempotent merge)


def test_alpaca_http_error_raises_with_status():
    http = Http([Resp(status=403, text="forbidden")])
    with pytest.raises(DataSourceError, match="alpaca 403: forbidden"):
        fetch_alpaca(
            "A", "1d", NOW - timedelta(days=9), NOW - timedelta(days=8), session=http, env=ENV
        )


def test_alpaca_no_rows_returns_empty_frame():
    http = Http([Resp(data={"bars": {"A": []}}), Resp(data={"bars": {}})])
    for _ in range(2):
        out = fetch_alpaca(
            "A", "1d", NOW - timedelta(days=9), NOW - timedelta(days=8), session=http, env=ENV
        )
        assert out.empty


def test_alpaca_sip_end_clamped_to_free_window(monkeypatch):
    monkeypatch.setattr(hist, "now_utc", lambda: NOW)
    http = Http([Resp(data={"bars": {}})])
    fetch_alpaca(
        "A", "1m", NOW - timedelta(hours=2), NOW + timedelta(hours=1), session=http, env=ENV
    )
    assert http.calls[0]["params"]["end"] == "2026-03-03T15:44:00Z"  # NOW - 16 min


def test_alpaca_sip_window_empty_makes_no_request(monkeypatch):
    monkeypatch.setattr(hist, "now_utc", lambda: NOW)
    http = Http([])
    out = fetch_alpaca("A", "1m", NOW - timedelta(minutes=5), NOW, session=http, env=ENV)
    assert out.empty and http.calls == []


def test_alpaca_iex_feed_is_not_clamped(monkeypatch):
    monkeypatch.setattr(hist, "now_utc", lambda: NOW)
    http = Http([Resp(data={"bars": {}})])
    fetch_alpaca("A", "1m", NOW - timedelta(minutes=5), NOW, feed="iex", session=http, env=ENV)
    assert http.calls[0]["params"]["end"] == "2026-03-03T16:00:00Z"


def test_alpaca_default_session_is_requests(monkeypatch):
    import requests

    created = []

    class S(requests.Session):
        def get(self, *a, **k):
            created.append(1)
            return Resp(data={"bars": {}})

    monkeypatch.setattr(requests, "Session", S)
    assert fetch_alpaca("A", "1d", NOW - timedelta(days=9), NOW - timedelta(days=8), env=ENV).empty
    assert created == [1]


# --- fetch_candles -------------------------------------------------------


def _patch_sources(monkeypatch, alpaca=None, yf=None):
    calls = []

    def fa(ticker, timeframe, start, end, env=None, **_):
        calls.append("alpaca")
        if isinstance(alpaca, Exception):
            raise alpaca
        return alpaca if alpaca is not None else hist._empty_frame()

    def fy(ticker, timeframe, start, end, prepost=False):
        calls.append(("yfinance", prepost))
        if isinstance(yf, Exception):
            raise yf
        return yf if yf is not None else hist._empty_frame()

    monkeypatch.setattr(hist, "fetch_alpaca", fa)
    monkeypatch.setattr(hist, "fetch_yfinance", fy)
    return calls


def test_fetch_candles_auto_without_keys_uses_yfinance_only(monkeypatch):
    calls = _patch_sources(monkeypatch, yf=_frame())
    res = fetch_candles("A", "5m", NOW - timedelta(days=1), NOW, env={})
    assert res.source == "yfinance" and res.rows == 3 and calls == [("yfinance", False)]


def test_fetch_candles_auto_with_keys_prefers_alpaca_then_stops(monkeypatch):
    calls = _patch_sources(monkeypatch, alpaca=_frame(), yf=_frame(5))
    res = fetch_candles("A", "5m", NOW - timedelta(days=1), NOW, env=ENV)
    assert res.source == "alpaca" and calls == ["alpaca"]


@pytest.mark.parametrize("alpaca", [RuntimeError("down"), None])  # exception and empty
def test_fetch_candles_falls_back_to_yfinance(monkeypatch, alpaca):
    calls = _patch_sources(monkeypatch, alpaca=alpaca, yf=_frame())
    res = fetch_candles("A", "5m", NOW - timedelta(days=1), NOW, env=ENV)
    assert res.source == "yfinance" and calls == ["alpaca", ("yfinance", False)]


def test_fetch_candles_all_sources_fail_returns_empty_result_labelled_last_source(monkeypatch):
    _patch_sources(monkeypatch, alpaca=RuntimeError("a"), yf=RuntimeError("b"))
    res = fetch_candles("A", "5m", NOW - timedelta(days=1), NOW, env=ENV)
    assert (
        res.rows == 0 and res.source == "yfinance" and res.frame.columns.tolist() == CANDLE_COLUMNS
    )


def test_fetch_candles_prefer_explicit_and_prepost_forces_yfinance(monkeypatch):
    calls = _patch_sources(monkeypatch, alpaca=_frame(), yf=_frame())
    assert fetch_candles("A", "5m", NOW, NOW, prefer="yfinance", env=ENV).source == "yfinance"
    assert fetch_candles("A", "5m", NOW, NOW, prefer="alpaca", env=ENV).source == "alpaca"
    calls.clear()
    res = fetch_candles("A", "5m", NOW, NOW, prefer="alpaca", env=ENV, prepost=True)
    assert res.source == "yfinance" and calls == [("yfinance", True)]  # no mixed-source series


def test_fetch_result_rows_property():
    assert FetchResult("A", "1d", "x", _frame(4)).rows == 4


# --- DB store/load (isolated in-memory SQLite, never the real DB) -----------


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield s
    engine.dispose()


def _count(db):
    return db.scalar(select(func.count()).select_from(Candle))


def test_store_empty_result_writes_nothing(db):
    assert store_candles(db, FetchResult("A", "5m", "yfinance", hist._empty_frame())) == 0
    assert _count(db) == 0


def test_store_is_idempotent_and_updates_in_place(db):
    result = FetchResult("A", "5m", "yfinance", _frame(3))
    assert store_candles(db, result) == 3
    db.flush()
    assert store_candles(db, result) == 3  # same rows again
    db.flush()
    assert _count(db) == 3

    revised = _frame(3).assign(close=lambda d: d["close"] + 10, high=lambda d: d["high"] + 20)
    store_candles(db, FetchResult("A", "5m", "alpaca", revised))
    db.flush()
    rows = db.scalars(select(Candle).order_by(Candle.ts)).all()
    assert len(rows) == 3
    assert [r.source for r in rows] == ["alpaca"] * 3  # source follows the latest write
    assert rows[0].close == pytest.approx(110.5)


def test_store_keys_are_ticker_timeframe_ts_not_ts_alone(db):
    f = _frame(2)
    store_candles(db, FetchResult("A", "5m", "yfinance", f))
    store_candles(db, FetchResult("B", "5m", "yfinance", f))
    store_candles(db, FetchResult("A", "1m", "yfinance", f))
    db.flush()
    assert _count(db) == 6


def test_store_overlapping_batches_merge_without_duplicates(db):
    store_candles(db, FetchResult("A", "5m", "yfinance", _frame(3)))
    db.flush()
    start2 = datetime(2026, 3, 2, 14, 40, tzinfo=UTC)  # overlaps the 3rd bar
    store_candles(db, FetchResult("A", "5m", "yfinance", _frame(3, start=start2)))
    db.flush()
    assert _count(db) == 5


def test_store_rejects_inconsistent_high_low_via_db_constraint(db):
    bad = _frame(1).assign(high=90.0, low=100.0)
    store_candles(db, FetchResult("A", "5m", "yfinance", bad))
    with pytest.raises(IntegrityError):
        db.flush()


def test_store_postgres_branch_emits_on_conflict_do_update():
    captured = []
    session = SimpleNamespace(
        bind=SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
        execute=lambda stmt: captured.append(stmt),
    )
    n = store_candles(session, FetchResult("A", "5m", "yfinance", _frame(3)))
    assert n == 3 and len(captured) == 1
    sql = str(captured[0].compile(dialect=postgresql.dialect()))
    assert "ON CONFLICT (ticker, timeframe, ts) DO UPDATE" in sql
    for col in ("open", "high", "low", "close", "volume", "source"):
        assert f"{col} = excluded.{col}" in sql


def test_load_roundtrip_orders_and_returns_utc(db):
    f = _frame(4).iloc[::-1]  # stored out of order
    store_candles(db, FetchResult("A", "5m", "yfinance", _normalise(f, "A")))
    db.flush()
    out = load_candles(db, "A", "5m")
    assert list(out.columns) == CANDLE_COLUMNS
    assert out["ts"].is_monotonic_increasing and str(out["ts"].dt.tz) == "UTC"
    assert out["close"].iloc[0] == 100.5


def test_load_filters_ticker_timeframe_and_inclusive_datetime_bounds(db):
    store_candles(db, FetchResult("A", "5m", "yfinance", _frame(4)))
    store_candles(db, FetchResult("B", "5m", "yfinance", _frame(4)))
    db.flush()
    lo, hi = datetime(2026, 3, 2, 14, 35, tzinfo=UTC), datetime(2026, 3, 2, 14, 40, tzinfo=UTC)
    out = load_candles(db, "A", "5m", start=lo, end=hi)
    assert list(out["ts"]) == [lo, hi]  # both bounds inclusive
    assert load_candles(db, "A", "1d").empty
    assert load_candles(db, "NOPE", "5m").empty


def test_load_date_bounds_are_midnight_utc_so_end_date_excludes_that_days_bars(db):
    """Characterization: `end=date(...)` means 00:00 UTC of that day, so intraday bars ON the
    end date are excluded. Callers wanting the whole day must pass end+1 day / a datetime."""
    f = _frame(3, start=datetime(2026, 3, 2, 14, 30, tzinfo=UTC))
    store_candles(db, FetchResult("A", "5m", "yfinance", f))
    db.flush()
    assert load_candles(db, "A", "5m", end=date(2026, 3, 2)).empty
    assert len(load_candles(db, "A", "5m", end=date(2026, 3, 3))) == 3
    assert len(load_candles(db, "A", "5m", start=date(2026, 3, 2))) == 3
    assert load_candles(db, "A", "5m", start=date(2026, 3, 3)).empty


def test_load_naive_datetime_bound_rejected(db):
    with pytest.raises(ValueError):
        load_candles(db, "A", "5m", start=datetime(2026, 3, 2))


def test_as_dt_helper():
    assert hist._as_dt(date(2026, 3, 2)) == datetime(2026, 3, 2, tzinfo=UTC)
    aware = datetime(2026, 3, 2, 9, tzinfo=timedelta_tz(-5))
    assert hist._as_dt(aware) == datetime(2026, 3, 2, 14, tzinfo=UTC)


def test_daily_bars_with_different_timestamp_conventions_are_not_merged(db):
    """Characterization (risk): yfinance stamps daily bars 00:00Z, while an ET-midnight
    convention (04:00/05:00Z, as in timeutils.floor_to_timeframe and, per Alpaca docs, its
    1Day bars - unverified offline) is a different key. The (ticker,timeframe,ts) upsert
    then keeps BOTH rows for one session."""
    yf_style = _frame(1, start=datetime(2026, 3, 2, 0, 0, tzinfo=UTC))
    alpaca_style = _frame(1, start=datetime(2026, 3, 2, 5, 0, tzinfo=UTC))
    store_candles(db, FetchResult("A", "1d", "yfinance", yf_style))
    store_candles(db, FetchResult("A", "1d", "alpaca", alpaca_style))
    db.flush()
    assert _count(db) == 2
