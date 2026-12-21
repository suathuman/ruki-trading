"""Characterization tests for EDGAR collectors (live atom feed + historical submissions)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from src.data.news import edgar_historical as eh
from src.data.news.edgar import MATERIAL_FORMS as LIVE_FORMS
from src.data.news.edgar import EdgarCollector, EdgarUserAgentMissing, _parse_iso
from src.data.news.edgar_historical import (
    EdgarHistorical,
    EventCalendar,
    Filing,
    _parse_date,
    _parse_datetime,
)

UA = "Test Person test@example.com"
NOLIMIT = SimpleNamespace(acquire=lambda: None)


class Resp:
    def __init__(self, status=200, json_data=None, text=""):
        self.status_code = status
        self._json = json_data
        self.text = text

    def json(self):
        return self._json


class Session:
    def __init__(self, routes):
        self.routes = routes  # url-substring -> Resp | callable
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params, "headers": headers, "timeout": timeout})
        for key, value in self.routes.items():
            if key in url:
                return value(url, params) if callable(value) else value
        return Resp(404)


# --------------------------------------------------------------------------
# Live atom collector
# --------------------------------------------------------------------------

ATOM = """<?xml version="1.0" encoding="ISO-8859-1" ?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <title>8-K - APPLE INC (AAPL) (Filer)</title>
    <link rel="alternate" href="https://www.sec.gov/Archives/edgar/data/320193/0000320193-24-000010-index.htm"/>
    <updated>2024-02-01T16:30:45-05:00</updated>
    <id>urn:tag:sec.gov,2008:accession-number=0000320193-24-000010</id>
  </entry>
  <entry>
    <title>8-K - TWO TICKERS (ABC) (XYZ) (Filer)</title>
    <updated>2024-02-01T09:00:00Z</updated>
  </entry>
  <entry>
    <title>8-K - NO DATE (NOD)</title>
    <updated></updated>
  </entry>
  <entry>
    <title>8-K - NAIVE (NVE)</title>
    <updated>2024-02-01T09:00:00</updated>
  </entry>
</feed>"""


def _collector(routes=None, **kw):
    c = EdgarCollector(user_agent=UA, session=Session(routes or {}), **kw)
    c._limiter = NOLIMIT
    return c


def test_collector_requires_user_agent_with_email():
    with pytest.raises(EdgarUserAgentMissing):
        EdgarCollector(env={})
    with pytest.raises(EdgarUserAgentMissing):
        EdgarCollector(user_agent="no-email-here", env={})
    assert EdgarCollector(env={"EDGAR_USER_AGENT": UA}).user_agent == UA


def test_collector_default_forms_and_http_session_lazy():
    import requests

    c = EdgarCollector(user_agent=UA)
    assert c.forms == LIVE_FORMS and "8-K" in c.forms
    assert isinstance(c._http(), requests.Session)


def test_parse_atom_extracts_fields_and_converts_offset_to_utc():
    items = _collector()._parse_atom(ATOM, "8-K", None)
    assert [i.headline for i in items][0] == "8-K - APPLE INC (AAPL) (Filer)"
    first = items[0]
    assert first.published_at == datetime(2024, 2, 1, 21, 30, 45, tzinfo=UTC)
    assert first.tickers == ["AAPL"]
    assert first.form_type == "8-K" and first.source == "edgar"
    assert first.url.endswith("0000320193-24-000010-index.htm")
    assert first.external_id == "edgar:urn:tag:sec.gov,2008:accession-number=0000320193-24-000010"


def test_parse_atom_fallbacks_multiple_tickers_missing_date_naive_is_utc():
    items = _collector()._parse_atom(ATOM, "8-K", None)
    assert len(items) == 3  # the entry with empty <updated> is dropped
    second, naive = items[1], items[2]
    assert second.tickers == ["ABC", "XYZ"]
    assert second.url is None
    assert (
        second.external_id == "edgar:8-K - TWO TICKERS (ABC) (XYZ) (Filer)"
    )  # id falls back to title
    assert naive.published_at == datetime(2024, 2, 1, 9, 0, tzinfo=UTC)  # naive assumed UTC


def test_parse_atom_since_filter_is_inclusive_of_boundary():
    boundary = datetime(2024, 2, 1, 9, 0, tzinfo=UTC)
    items = _collector()._parse_atom(ATOM, "8-K", boundary)
    assert {i.headline for i in items} == {
        "8-K - APPLE INC (AAPL) (Filer)",
        "8-K - TWO TICKERS (ABC) (XYZ) (Filer)",
        "8-K - NAIVE (NVE)",
    }
    later = _collector()._parse_atom(ATOM, "8-K", boundary + timedelta(seconds=1))
    assert [i.tickers for i in later] == [["AAPL"]]


def test_parse_atom_malformed_xml_returns_empty():
    assert _collector()._parse_atom("<feed><entry>", "8-K", None) == []


def test_parse_atom_naive_since_is_rejected():
    with pytest.raises(ValueError):
        _collector()._parse_atom(ATOM, "8-K", datetime(2024, 1, 1))


def test_fetch_swallows_naive_since_and_returns_empty():
    """Characterization (production risk): a naive `since` raises inside the per-form try,
    is logged as a warning, and fetch() silently returns [] for every form."""
    c = _collector({"browse-edgar": Resp(text=ATOM)}, forms={"8-K"})
    assert c.fetch(since=datetime(2024, 1, 1)) == []


def test_fetch_queries_each_form_sorted_with_user_agent_and_survives_failures():
    def route(url, params):
        if params["type"] == "10-K":
            raise RuntimeError("boom")
        if params["type"] == "4":
            return Resp(status=503)
        return Resp(text=ATOM)

    c = _collector({"browse-edgar": route}, forms={"8-K", "10-K", "4"})
    out = c.fetch()
    assert [call["params"]["type"] for call in c._session.calls] == ["10-K", "4", "8-K"]
    assert all(call["headers"]["User-Agent"] == UA for call in c._session.calls)
    assert c._session.calls[0]["params"]["output"] == "atom"
    assert len(out) == 3 and {o.form_type for o in out} == {"8-K"}


def test_company_submissions_zero_pads_cik_and_handles_errors():
    c = _collector({"CIK0000320193.json": Resp(json_data={"cik": "320193"})})
    assert c.company_submissions("320193") == {"cik": "320193"}
    assert c.company_submissions(320193) == {"cik": "320193"}
    assert c.company_submissions("999") == {}  # 404 -> empty


@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, None),
        ("", None),
        ("garbage", None),
        ("2024-02-01T09:00:00Z", datetime(2024, 2, 1, 9, 0, tzinfo=UTC)),
        ("2024-02-01T09:00:00+01:00", datetime(2024, 2, 1, 8, 0, tzinfo=UTC)),
        ("2024-02-01T09:00:00", datetime(2024, 2, 1, 9, 0, tzinfo=UTC)),
    ],
)
def test_parse_iso(raw, expected):
    assert _parse_iso(raw) == expected


# --------------------------------------------------------------------------
# Historical submissions
# --------------------------------------------------------------------------

TICKERS = {
    "0": {"cik_str": 320193, "ticker": "aapl", "title": "Apple Inc."},
    "1": {"cik_str": 1652044, "ticker": "GOOGL", "title": "Alphabet"},
    "2": {"cik_str": 1652044, "ticker": "GOOG", "title": "Alphabet"},
}

RECENT = {
    "form": ["8-K", "10-Q", "SC 13G", "8-K", "4"],
    "filingDate": ["2024-02-01", "2024-02-02", "2024-02-03", "2023-11-02", ""],
    "accessionNumber": [
        "0000320193-24-000010",
        "0000320193-24-000011",
        "0000320193-24-000012",
        "0000320193-23-000099",
        "0000320193-24-000013",
    ],
    "items": ["2.02,9.01", "", "", "5.02", ""],
    "reportDate": ["2024-02-01", "2023-12-30", "", "2023-11-02", ""],
    "acceptanceDateTime": ["2024-02-01T21:30:45.000Z", "2024-02-02T21:05:00.000Z", "", "", ""],
    "primaryDocument": ["a.htm", "b.htm", "c.htm", "d.htm", "e.htm"],
}


def _hist(routes=None, **kw):
    h = EdgarHistorical(user_agent=UA, session=Session(routes or {}), **kw)
    h._limiter = NOLIMIT
    return h


def _std_routes(payload=None, extra=None):
    routes = {
        "company_tickers.json": Resp(json_data=TICKERS),
        "CIK0000320193.json": Resp(
            json_data=payload or {"filings": {"recent": RECENT, "files": []}}
        ),
    }
    routes.update(extra or {})
    return routes


def test_historical_requires_ua():
    with pytest.raises(EdgarUserAgentMissing):
        EdgarHistorical(env={})
    with pytest.raises(EdgarUserAgentMissing):
        EdgarHistorical(user_agent="x", env={})
    assert EdgarHistorical(env={"EDGAR_USER_AGENT": UA}).user_agent == UA


def test_ticker_to_cik_uppercases_and_zero_pads():
    m = _hist(_std_routes()).ticker_to_cik()
    assert m == {"AAPL": "0000320193", "GOOGL": "0001652044", "GOOG": "0001652044"}


def test_ticker_to_cik_http_error_returns_empty():
    assert _hist({"company_tickers.json": Resp(status=429)}).ticker_to_cik() == {}


def test_ticker_to_cik_is_cached_per_instance():
    h = _hist(_std_routes())
    h.ticker_to_cik()
    h.ticker_to_cik()
    assert sum("company_tickers" in c["url"] for c in h._session.calls) == 1


@pytest.mark.xfail(
    strict=True,
    reason="BUG: src/data/news/edgar_historical.py:190-191 @lru_cache also caches the empty {} "
    "returned on HTTP failure, so one transient SEC error makes every later lookup "
    "on that instance return 'no CIK' without retrying",
)
def test_ticker_to_cik_failure_must_not_be_cached():
    state = {"n": 0}

    def tickers(url, params):
        state["n"] += 1
        return Resp(status=503) if state["n"] == 1 else Resp(json_data=TICKERS)

    h = _hist({"company_tickers.json": tickers})
    assert h.ticker_to_cik() == {}
    assert h.ticker_to_cik().get("AAPL") == "0000320193"


def test_fetch_filings_filters_forms_parses_fields_and_sorts_by_date():
    out = _hist(_std_routes()).fetch_filings("aapl")
    # SC 13G not in MATERIAL_FORMS; filing with empty date dropped
    assert [f.accession for f in out] == [
        "0000320193-23-000099",
        "0000320193-24-000010",
        "0000320193-24-000011",
    ]
    earn = out[1]
    assert earn.ticker == "AAPL" and earn.cik == "0000320193" and earn.form == "8-K"
    assert earn.items == ("2.02", "9.01") and earn.is_earnings
    assert earn.report_date == date(2024, 2, 1)
    assert earn.acceptance_datetime == datetime(2024, 2, 1, 21, 30, 45, tzinfo=UTC)
    assert earn.primary_document == "a.htm"
    assert out[0].acceptance_datetime is None and out[0].items == ("5.02",)


def test_fetch_filings_accession_format_preserved():
    for f in _hist(_std_routes()).fetch_filings("AAPL"):
        parts = f.accession.split("-")
        assert [len(p) for p in parts] == [10, 2, 6]


def test_fetch_filings_custom_forms_and_since():
    h = _hist(_std_routes())
    out = h.fetch_filings("AAPL", forms={"SC 13G"})
    assert [f.form for f in out] == ["SC 13G"]
    out = h.fetch_filings("AAPL", since=date(2024, 2, 1))
    assert [f.filing_date for f in out] == [date(2024, 2, 1), date(2024, 2, 2)]  # inclusive


def test_fetch_filings_unknown_ticker_or_http_error():
    assert _hist(_std_routes()).fetch_filings("ZZZZ") == []
    routes = _std_routes()
    routes["CIK0000320193.json"] = Resp(status=500)
    assert _hist(routes).fetch_filings("AAPL") == []


def test_fetch_filings_follows_extra_files_and_prunes_by_since():
    older = {
        "form": ["8-K"],
        "filingDate": ["2015-05-05"],
        "accessionNumber": ["0000320193-15-000001"],
        "items": ["2.02"],
        "reportDate": [""],
        "acceptanceDateTime": [""],
        "primaryDocument": ["o.htm"],
    }
    payload = {
        "filings": {
            "recent": RECENT,
            "files": [
                {"name": "CIK0000320193-submissions-001.json", "filingTo": "2016-01-01"},
                {"name": "", "filingTo": "2010-01-01"},
                {"name": "missing.json"},
                {"name": "bad-date.json", "filingTo": "not-a-date"},
            ],
        }
    }
    extra = {
        "submissions-001.json": Resp(json_data=older),
        "bad-date.json": Resp(json_data=older),
        "missing.json": Resp(status=404),
    }
    h = _hist(_std_routes(payload, extra))
    out = h.fetch_filings("AAPL")
    assert out[0].accession == "0000320193-15-000001"  # sorted ascending, old file merged
    assert len(out) == 5  # 3 recent + same older block via two files (no dedupe)
    urls = [c["url"] for c in h._session.calls]
    assert any(u.endswith("submissions-001.json") for u in urls)

    h2 = _hist(_std_routes(payload, extra))
    out2 = h2.fetch_filings("AAPL", since=date(2020, 1, 1))
    urls2 = [c["url"] for c in h2._session.calls]
    assert not any(u.endswith("submissions-001.json") for u in urls2)  # filingTo < since -> skipped
    assert all(f.filing_date >= date(2020, 1, 1) for f in out2)

    h3 = _hist(_std_routes(payload, extra))
    h3.fetch_filings("AAPL", include_history=False)
    assert not any("submissions-001" in c["url"] for c in h3._session.calls)


def test_parse_block_tolerates_ragged_and_missing_arrays():
    h = _hist()
    block = {"form": ["8-K", "8-K"], "filingDate": ["2024-01-02"], "accessionNumber": []}
    out = h._parse_block("aapl", "0000320193", block, {"8-K"}, None)
    assert len(out) == 1  # second row has no date -> dropped
    f = out[0]
    assert f.accession == "" and f.items == () and f.report_date is None
    assert f.acceptance_datetime is None
    assert h._parse_block("A", "1", {}, {"8-K"}, None) == []


# --- Filing semantics ----------------------------------------------------


def _filing(items=(), form="8-K", accepted=None, d=date(2024, 2, 1), ticker="AAPL"):
    return Filing(
        ticker,
        "0000320193",
        form,
        d,
        "0000320193-24-000010",
        tuple(items),
        acceptance_datetime=accepted,
    )


def test_item_codes_drop_unknown_and_blank():
    f = _filing(["2.02", "9.99", "", "8.01 extra words"])
    assert f.item_codes == ("2.02", "8.01")


def test_importance_takes_max_not_sum():
    assert _filing(["9.01", "8.01", "2.02"]).importance == 0.85
    assert _filing([]).importance == 0.30
    assert _filing(["9.99"]).importance == 0.30  # unknown only
    assert _filing(form="10-Q").importance == 0.50
    assert _filing(form="SC 13D").importance == 0.80
    assert _filing(form="SC 13G").importance == 0.20  # unlisted form


def test_direction_hint_weighted_and_zero_without_codes():
    assert _filing(["2.02"]).direction_hint == 0.0
    assert _filing([]).direction_hint == 0.0
    f = _filing(["1.03", "9.01"])
    expected = (0.95 * -0.9 + 0.10 * 0.0) / (0.95 + 0.10)
    assert f.direction_hint == pytest.approx(expected)
    assert -1.0 <= f.direction_hint <= 1.0


def test_description():
    assert _filing([]).description == "8-K dosyalamasi"
    assert "FINANSAL SONUCLAR" in _filing(["2.02"]).description


def test_timestamp_prefers_acceptance_and_falls_back_to_utc_midnight():
    acc = datetime(2024, 2, 1, 21, 30, tzinfo=UTC)  # 16:30 ET, after the close
    assert _filing(accepted=acc).timestamp_utc == acc
    assert _filing().timestamp_utc == datetime(2024, 2, 1, tzinfo=UTC)


def test_after_close_acceptance_is_after_the_et_session_close():
    from src.utils.timeutils import to_market

    f = _filing(accepted=datetime(2024, 2, 1, 21, 30, tzinfo=UTC))
    et = to_market(f.timestamp_utc)
    assert (et.hour, et.minute) == (16, 30) and et.date() == f.filing_date


def test_acceptance_across_dst_maps_to_correct_et_hour():
    from src.utils.timeutils import to_market

    winter = to_market(datetime(2024, 3, 8, 21, 30, tzinfo=UTC))  # EST
    summer = to_market(datetime(2024, 3, 11, 20, 30, tzinfo=UTC))  # EDT (after Mar 10)
    assert winter.hour == 16 and summer.hour == 16


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("2024-02-01", date(2024, 2, 1)),
        ("2024-02-01T12:00:00", date(2024, 2, 1)),
        ("", None),
        (None, None),
        ("2024-13-45", None),
        ("abc", None),
    ],
)
def test_parse_date(raw, expected):
    assert _parse_date(raw) == expected


def test_parse_datetime_variants():
    assert _parse_datetime("2024-02-01T21:30:45.000Z") == datetime(
        2024, 2, 1, 21, 30, 45, tzinfo=UTC
    )
    assert _parse_datetime("2024-02-01T16:30:45-05:00") == datetime(
        2024, 2, 1, 21, 30, 45, tzinfo=UTC
    )
    assert _parse_datetime("2024-02-01T16:30:45") == datetime(2024, 2, 1, 16, 30, 45, tzinfo=UTC)
    assert _parse_datetime("") is None and _parse_datetime("nope") is None


# --- EventCalendar -------------------------------------------------------


def test_event_calendar_indexing_and_earnings():
    cal = EventCalendar()
    f1 = _filing(["2.02"], d=date(2024, 2, 1))
    f2 = _filing(["5.02"], d=date(2024, 2, 1))
    f3 = _filing(["2.02"], d=date(2024, 5, 2))
    other = _filing(["2.02"], d=date(2024, 2, 1), ticker="MSFT")
    cal.add_many([f1, f2, f3, other])
    assert cal.on("AAPL", date(2024, 2, 1)) == [f1, f2]
    assert cal.on("AAPL", date(2024, 2, 2)) == [] and cal.on("NOPE", date(2024, 2, 1)) == []
    assert cal.earnings_dates("AAPL") == {date(2024, 2, 1), date(2024, 5, 2)}
    assert cal.earnings_dates("NOPE") == set()
    assert cal.tickers == ["AAPL", "MSFT"]
    assert cal.stats() == {"semboller": 2, "olay_gunleri": 3, "dosyalama": 4, "kazanc_olayi": 3}


def test_catalog_is_well_formed():
    for code, (desc, importance, direction) in eh.ITEM_CATALOG.items():
        assert desc and 0 <= importance <= 1 and -1 <= direction <= 1, code
