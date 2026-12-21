"""Characterization tests for WikipediaIndexHistory (HTTP mocked) and IndexHistory edges."""

from __future__ import annotations

import itertools
import string
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from src.data import index_history as ih
from src.data.index_history import IndexHistory, MembershipSnapshot, WikipediaIndexHistory


class FakeResp:
    def __init__(self, status=200, json_data=None, text=""):
        self.status_code = status
        self._json = json_data
        self.text = text

    def json(self):
        return self._json


class FakeSession:
    """Routes by URL; records every call."""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params, "headers": headers, "timeout": timeout})
        return self.handler(url, params)


def _client(handler, **kw):
    c = WikipediaIndexHistory(session=FakeSession(handler), **kw)
    c._limiter = SimpleNamespace(acquire=lambda: None)  # no sleeping in tests
    return c


def _tickers(n):
    combos = ("".join(p) for p in itertools.product(string.ascii_uppercase, repeat=3))
    return list(itertools.islice(combos, n))


def _page(symbols, header="Symbol", extra_tables=""):
    rows = "".join(f"<tr><td>{s}</td><td>Co {i}</td></tr>" for i, s in enumerate(symbols))
    return (
        f"<html><body>{extra_tables}<table><tr><th>{header}</th><th>Security</th></tr>"
        f"{rows}</table></body></html>"
    )


def _rev_payload(revid, ts):
    return {"query": {"pages": {"1": {"revisions": [{"revid": revid, "timestamp": ts}]}}}}


# --- IndexHistory edges --------------------------------------------------


def test_add_sorts_snapshots_chronologically():
    h = IndexHistory()
    h.add(MembershipSnapshot(date(2023, 1, 1), {"B"}))
    h.add(MembershipSnapshot(date(2021, 1, 1), {"A"}))
    assert [s.as_of for s in h.snapshots] == [date(2021, 1, 1), date(2023, 1, 1)]
    assert h.current == {"B"} and h.dropped == {"A"}


def test_members_at_on_snapshot_date_is_inclusive_and_never_looks_forward():
    h = IndexHistory()
    h.add(MembershipSnapshot(date(2021, 1, 1), {"A"}))
    h.add(MembershipSnapshot(date(2022, 1, 1), {"A", "NEW"}))
    assert h.members_at(date(2022, 1, 1)) == {"A", "NEW"}
    assert h.members_at(date(2021, 12, 31)) == {"A"}  # NEW not visible a day early


def test_members_before_first_snapshot_returns_first_snapshot_known_leak():
    """Documented-by-test: before the first snapshot the FIRST snapshot is used, so
    tickers added later than the query date can appear (mild look-ahead at the edge)."""
    h = IndexHistory()
    h.add(MembershipSnapshot(date(2021, 1, 1), {"A", "ADDED_2020"}))
    assert h.was_member("ADDED_2020", date(2015, 1, 1))


def test_duplicate_as_of_last_added_wins():
    h = IndexHistory()
    h.add(MembershipSnapshot(date(2021, 1, 1), {"OLD"}))
    h.add(MembershipSnapshot(date(2021, 1, 1), {"NEW"}))
    assert h.members_at(date(2021, 6, 1)) == {"NEW"}


def test_single_snapshot_survivors_equals_current_and_nothing_dropped():
    h = IndexHistory([MembershipSnapshot(date(2021, 1, 1), {"A", "B"})])
    assert h.survivors == {"A", "B"} and h.dropped == set()
    assert len(h.snapshots[0]) == 2


def test_summary_reports_bias_percentage():
    h = IndexHistory()
    h.add(MembershipSnapshot(date(2021, 1, 1), {"A", "B"}))
    h.add(MembershipSnapshot(date(2022, 1, 1), {"A", "C"}))
    text = h.summary()
    assert "2 anlik goruntu" in text and "2021-01-01 -> 2022-01-01" in text
    assert "%33.3" in text  # 1 dropped of 3 ever


def test_membership_set_is_not_mutated_by_queries():
    h = IndexHistory([MembershipSnapshot(date(2021, 1, 1), {"A"})])
    got = h.members_at(date(2021, 2, 1))
    assert got is h.snapshots[0].tickers  # returns the live set (aliasing, characterized)


# --- revision_at ---------------------------------------------------------


def test_revision_at_parses_id_and_utc_timestamp_and_query_params():
    c = _client(lambda u, p: FakeResp(json_data=_rev_payload(987, "2021-06-30T23:59:58Z")))
    rev = c.revision_at(date(2021, 7, 1))
    assert rev == (987, datetime(2021, 6, 30, 23, 59, 58, tzinfo=UTC))
    call = c._session.calls[0]
    assert call["params"]["rvstart"] == "2021-07-01T00:00:00Z"
    assert call["params"]["rvdir"] == "older"  # only revisions at/before the date
    assert call["headers"]["User-Agent"].startswith("Ruki")
    assert call["timeout"] == 30


def test_revision_at_custom_user_agent():
    c = _client(
        lambda u, p: FakeResp(json_data=_rev_payload(1, "2021-01-01T00:00:00Z")),
        user_agent="Me me@example.com",
    )
    c.revision_at(date(2021, 1, 2))
    assert c._session.calls[0]["headers"]["User-Agent"] == "Me me@example.com"


@pytest.mark.parametrize(
    "resp",
    [
        FakeResp(status=503),
        FakeResp(json_data={}),
        FakeResp(json_data={"query": {"pages": {"-1": {"missing": ""}}}}),
        FakeResp(json_data={"query": {"pages": {"1": {"revisions": []}}}}),
    ],
)
def test_revision_at_returns_none_on_bad_payloads(resp):
    assert _client(lambda u, p: resp).revision_at(date(2021, 1, 1)) is None


# --- members_from_revision ----------------------------------------------


def test_members_parsed_normalised_and_validated():
    syms = _tickers(110) + ["brk.b", " bf.b ", "123", "TOOLONGSYMBOLX", "nan"]
    c = _client(lambda u, p: FakeResp(text=_page(syms)))
    members = c.members_from_revision(5)
    assert "BRK-B" in members and "BF-B" in members  # dots -> dashes, upper-case, stripped
    assert "123" not in members and "TOOLONGSYMBOLX" not in members
    assert "NAN" not in members  # pandas read_html turns the literal "nan" into NaN -> dropped
    assert len(members) == 110 + 2
    assert c._session.calls[0]["params"] == {"oldid": 5}


def test_small_table_is_ignored_as_not_the_constituent_table():
    c = _client(lambda u, p: FakeResp(text=_page(_tickers(99))))
    assert c.members_from_revision(1) == set()


def test_exactly_100_rows_is_accepted():
    c = _client(lambda u, p: FakeResp(text=_page(_tickers(100))))
    assert len(c.members_from_revision(1)) == 100


def test_largest_valid_table_wins_and_other_tables_ignored():
    small = (
        "<table><tr><th>Ticker</th></tr>"
        + "".join(f"<tr><td>{s}</td></tr>" for s in _tickers(105))
        + "</table>"
    )
    c = _client(lambda u, p: FakeResp(text=_page(_tickers(120)[::-1], extra_tables=small)))
    assert len(c.members_from_revision(1)) == 120


@pytest.mark.parametrize("header", ["Ticker", "ticker symbol", "SYMBOL"])
def test_symbol_column_aliases_case_insensitive(header):
    c = _client(lambda u, p: FakeResp(text=_page(_tickers(101), header=header)))
    assert len(c.members_from_revision(1)) == 101


def test_table_without_symbol_column_yields_empty():
    c = _client(lambda u, p: FakeResp(text=_page(_tickers(120), header="Company")))
    assert c.members_from_revision(1) == set()


def test_http_error_and_no_tables_yield_empty_set():
    assert _client(lambda u, p: FakeResp(status=500)).members_from_revision(1) == set()
    assert (
        _client(lambda u, p: FakeResp(text="<html>no tables</html>")).members_from_revision(1)
        == set()
    )


# --- build ---------------------------------------------------------------


def _build_handler(revisions, pages):
    """revisions: {iso date -> (revid, ts) | None}; pages: {revid -> symbols}."""

    def handler(url, params):
        if url == ih.WIKI_API:
            key = params["rvstart"][:10]
            rev = revisions.get(key)
            if rev is None:
                return FakeResp(json_data={"query": {"pages": {"-1": {"missing": ""}}}})
            return FakeResp(json_data=_rev_payload(*rev))
        return FakeResp(text=_page(pages[params["oldid"]]))

    return handler


def test_build_steps_by_days_and_skips_missing_revision_and_empty_members():
    revisions = {
        "2021-01-01": (11, "2020-12-31T10:00:00Z"),
        "2021-01-11": None,  # no revision -> skipped
        "2021-01-21": (13, "2021-01-20T10:00:00Z"),
        "2021-01-31": (14, "2021-01-30T10:00:00Z"),
    }
    pages = {11: _tickers(100), 13: _tickers(120), 14: ["only-few"]}  # 14: too small -> empty
    c = _client(_build_handler(revisions, pages))
    hist = c.build(date(2021, 1, 1), end=date(2021, 1, 31), step_days=10)
    assert [s.as_of for s in hist.snapshots] == [date(2021, 1, 1), date(2021, 1, 21)]
    assert [s.revision_id for s in hist.snapshots] == [11, 13]
    assert [len(s) for s in hist.snapshots] == [100, 120]


def test_build_end_inclusive_and_as_of_is_requested_date_not_revision_date():
    revisions = {"2021-03-01": (7, "2020-01-01T00:00:00Z")}
    c = _client(_build_handler(revisions, {7: _tickers(100)}))
    hist = c.build(date(2021, 3, 1), end=date(2021, 3, 1))
    assert len(hist.snapshots) == 1
    assert hist.snapshots[0].as_of == date(2021, 3, 1)  # stale revision stamped with query date


def test_build_default_end_is_today_and_start_after_end_is_empty(monkeypatch):
    c = _client(_build_handler({}, {}))
    assert c.build(date.today() + timedelta(days=5)).snapshots == []
    assert c._session.calls == []


def test_build_membership_feeds_point_in_time_universe():
    revisions = {
        "2021-01-01": (1, "2020-12-31T00:00:00Z"),
        "2022-01-01": (2, "2021-12-31T00:00:00Z"),
    }
    a, b = _tickers(110), _tickers(110)[:105] + ["ZZA", "ZZB", "ZZC", "ZZD", "ZZE"]
    c = _client(_build_handler(revisions, {1: a, 2: b}))
    hist = c.build(date(2021, 1, 1), end=date(2022, 1, 1), step_days=365)
    gone = set(a) - set(b)
    assert gone and gone <= hist.dropped
    assert not (gone & hist.members_at(date(2022, 6, 1)))
    assert gone <= hist.members_at(date(2021, 6, 1))
    assert "ZZA" not in hist.members_at(date(2021, 6, 1))


def test_default_session_is_lazily_created_requests_session(monkeypatch):
    import requests

    c = WikipediaIndexHistory()
    assert c._session is None
    s = c._http()
    assert isinstance(s, requests.Session) and c._http() is s
