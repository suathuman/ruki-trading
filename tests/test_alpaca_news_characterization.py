"""Characterization tests: src/data/news/alpaca_news.py (no network).

The HTTP session is a real `requests.Session` subclass whose `request` first
binds the kwargs against the genuine `requests.Session.request` signature (so
an invalid kwarg fails the test exactly as it would in production) and then
returns canned responses instead of touching the network.

Module status: AlpacaNewsCollector is NOT imported anywhere under src/ or
scripts/ (only the source weight "alpaca_news" in scorer.py references the
name), i.e. it is off the live orchestrator import path.
"""

from __future__ import annotations

import copy
import inspect
import json
from datetime import UTC, datetime, timedelta, timezone

import pytest
import requests

import src.data.news.alpaca_news as mod
from src.data.news.alpaca_news import NEWS_URL, AlpacaNewsCollector, _parse
from src.data.news.base import RawNews

ENV = {"ALPACA_API_KEY": "key-1", "ALPACA_API_SECRET": "sec-1"}
NOW = datetime(2026, 3, 9, 15, 42, 7, tzinfo=UTC)


class FakeResponse:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self._payload = payload
        self.text = text or (json.dumps(payload) if payload not in (None, _RAISE) else "")

    def json(self):
        if self._payload is _RAISE:
            raise ValueError("bad json")
        return self._payload


_RAISE = object()


class StrictSession(requests.Session):
    """Validates call kwargs against the real signature; records deep-copied calls."""

    def __init__(self, responses):
        super().__init__()
        self.responses = list(responses)
        self.calls: list[dict] = []

    def request(self, method, url, **kwargs):  # noqa: ANN001, ANN201
        inspect.signature(requests.Session.request).bind(None, method, url, **kwargs)
        self.calls.append({"method": method, "url": url, **copy.deepcopy(kwargs)})
        if not self.responses:
            raise AssertionError("unexpected extra HTTP call")
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def item(i, created="2026-03-09T14:00:00Z", **kw):
    base = {"id": i, "created_at": created, "headline": f"h{i}", "summary": f"s{i}", "content": f"c{i}",
            "url": f"https://x/{i}", "symbols": ["AAPL"]}  # fmt: skip
    base.update(kw)
    return base


def page(items, token=None):
    return FakeResponse(200, {"news": items, "next_page_token": token})


@pytest.fixture
def collect(monkeypatch):
    """Factory: collector with a no-sleep limiter and frozen clock."""
    monkeypatch.setattr(mod, "now_utc", lambda: NOW)

    def make(responses, env=ENV):
        sess = StrictSession(responses)
        c = AlpacaNewsCollector(session=sess, env=env)
        c.acquired = 0

        def acquire():
            c.acquired += 1

        monkeypatch.setattr(c._limiter, "acquire", acquire)
        return c, sess

    return make


class TestAvailability:
    def test_no_credentials_not_available_and_no_http(self, collect):
        c, s = collect([], env={})
        assert not c.is_available and c.fetch() == [] and s.calls == []

    @pytest.mark.parametrize("env", [{"ALPACA_API_KEY": "k"}, {"ALPACA_API_SECRET": "s"},
                                     {"ALPACA_API_KEY": "", "ALPACA_API_SECRET": "s"}])  # fmt: skip
    def test_partial_credentials_unavailable(self, collect, env):
        c, s = collect([], env=env)
        assert not c.is_available and c.fetch() == [] and s.calls == []

    def test_credentials_available(self, collect):
        assert collect([])[0].is_available

    def test_env_default_reads_process_environment(self, monkeypatch):
        monkeypatch.delenv("ALPACA_API_KEY", raising=False)
        monkeypatch.delenv("ALPACA_API_SECRET", raising=False)
        assert not AlpacaNewsCollector().is_available
        monkeypatch.setenv("ALPACA_API_KEY", "k")
        monkeypatch.setenv("ALPACA_API_SECRET", "s")
        assert AlpacaNewsCollector().is_available

    def test_source_name(self):
        assert AlpacaNewsCollector.source_name == "alpaca_news"


class TestRequestShape:
    def test_default_request(self, collect):
        c, s = collect([page([])])
        assert c.fetch() == []
        (call,) = s.calls
        assert call["method"] == "GET" and call["url"] == NEWS_URL
        assert call["headers"] == {"APCA-API-KEY-ID": "key-1", "APCA-API-SECRET-KEY": "sec-1"}
        assert call["timeout"] == 20
        assert call["params"] == {
            "start": "2026-03-09T00:00:00Z", "limit": 50, "include_content": "true", "sort": "desc",
        }  # fmt: skip
        assert c.acquired == 1

    def test_since_normalised_to_utc_z_suffix(self, collect):
        c, s = collect([page([])])
        c.fetch(since=datetime(2026, 3, 9, 10, 0, tzinfo=timezone(timedelta(hours=-4))))
        assert s.calls[0]["params"]["start"] == "2026-03-09T14:00:00Z"

    def test_since_microseconds_kept(self, collect):
        c, s = collect([page([])])
        c.fetch(since=datetime(2026, 3, 9, 10, 0, 0, 123456, tzinfo=UTC))
        assert s.calls[0]["params"]["start"] == "2026-03-09T10:00:00.123456Z"

    def test_naive_since_raises_before_any_http(self, collect):
        c, s = collect([])
        with pytest.raises(ValueError, match="naive"):
            c.fetch(since=datetime(2026, 3, 9, 10, 0))
        assert s.calls == []

    def test_symbols_joined_and_empty_list_omitted(self, collect):
        c, s = collect([page([]), page([])])
        c.fetch(symbols=["AAPL", "MSFT"])
        c.fetch(symbols=[])
        assert (
            s.calls[0]["params"]["symbols"] == "AAPL,MSFT" and "symbols" not in s.calls[1]["params"]
        )

    def test_default_session_is_a_real_requests_session_when_none_given(self, monkeypatch):
        made = []

        class Spy(StrictSession):
            def __init__(self):
                super().__init__([page([])])
                made.append(self)

        monkeypatch.setattr(requests, "Session", Spy)
        monkeypatch.setattr(mod, "now_utc", lambda: NOW)
        c = AlpacaNewsCollector(env=ENV)
        monkeypatch.setattr(c._limiter, "acquire", lambda: None)
        assert c.fetch() == [] and len(made) == 1 and made[0].calls[0]["url"] == NEWS_URL


class TestParsingItems:
    def test_fields_mapped(self, collect):
        c, _ = collect([page([item(7)])])
        (n,) = c.fetch()
        assert isinstance(n, RawNews)
        assert n.external_id == "alpaca:7" and n.source == "alpaca_news"
        assert n.published_at == datetime(2026, 3, 9, 14, 0, tzinfo=UTC)
        assert (n.headline, n.body, n.url, n.tickers) == ("h7", "c7", "https://x/7", ["AAPL"])

    def test_body_falls_back_to_summary_then_none(self, collect):
        c, _ = collect([page([item(1, content=""), item(2, content=None, summary="only"),
                              item(3, content=None, summary=None)])])  # fmt: skip
        got = c.fetch()
        assert [n.body for n in got] == ["s1", "only", None]

    def test_missing_or_bad_timestamp_dropped(self, collect):
        c, _ = collect(
            [
                page(
                    [
                        item(1, created=None),
                        item(2, created=""),
                        item(3, created="garbage"),
                        item(4),
                    ]
                )
            ]
        )
        assert [n.external_id for n in c.fetch()] == ["alpaca:4"]

    def test_missing_headline_and_symbols_defaults(self, collect):
        c, _ = collect([page([{"id": 9, "created_at": "2026-03-09T14:00:00Z"}])])
        (n,) = c.fetch()
        assert n.headline == "" and n.tickers == [] and n.url is None and n.body is None

    def test_missing_id_gives_literal_none_id(self, collect):
        c, _ = collect([page([{"created_at": "2026-03-09T14:00:00Z"}])])
        assert c.fetch()[0].external_id == "alpaca:None"

    def test_symbols_none_and_ticker_list_copied(self, collect):
        payload = item(1, symbols=None)
        c, _ = collect([page([payload])])
        assert c.fetch()[0].tickers == []

    def test_news_null_or_missing_is_empty(self, collect):
        assert collect([FakeResponse(200, {"news": None})])[0].fetch() == []
        assert collect([FakeResponse(200, {})])[0].fetch() == []

    def test_order_preserved_as_returned(self, collect):
        c, _ = collect([page([item(2), item(1), item(3)])])
        assert [n.external_id for n in c.fetch()] == ["alpaca:2", "alpaca:1", "alpaca:3"]


class TestPagination:
    def test_follows_next_page_token_then_stops(self, collect):
        c, s = collect([page([item(1)], token="T2"), page([item(2)], token=None)])
        got = c.fetch()
        assert [n.external_id for n in got] == ["alpaca:1", "alpaca:2"]
        assert (
            "page_token" not in s.calls[0]["params"] and s.calls[1]["params"]["page_token"] == "T2"
        )
        assert c.acquired == 2  # rate limiter used per request

    def test_page_token_replaced_each_page(self, collect):
        c, s = collect([page([item(1)], "A"), page([item(2)], "B"), page([item(3)], None)])
        c.fetch()
        assert [x["params"].get("page_token") for x in s.calls] == [None, "A", "B"]

    def test_stops_once_200_items_collected(self, collect):
        pages = [page([item(i * 100 + j) for j in range(50)], token=f"T{i}") for i in range(10)]
        c, s = collect(pages)
        got = c.fetch()
        assert len(got) == 200 and len(s.calls) == 4

    def test_cap_is_checked_after_the_page_so_it_can_overshoot(self, collect):
        c, s = collect(
            [
                page([item(i) for i in range(150)], "A"),
                page([item(1000 + i) for i in range(150)], "B"),
            ]
        )
        assert len(c.fetch()) == 300 and len(s.calls) == 2

    def test_dropped_items_do_not_count_toward_cap(self, collect):
        bad = [item(i, created=None) for i in range(250)]
        c, s = collect([page(bad, "A"), page([item(1)], None)])
        assert len(c.fetch()) == 1 and len(s.calls) == 2

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "BUG: src/data/news/alpaca_news.py:56 `while True` has no page cap; the 200-item cap "
            "only counts items, so a server that keeps returning an empty page with a "
            "next_page_token loops forever (the test aborts it after 50 calls). Off the live "
            "path (module is not imported by the orchestrator)."
        ),
    )
    def test_empty_pages_with_endless_token_should_be_bounded(self, collect):
        class Endless(StrictSession):
            def request(self, method, url, **kwargs):
                inspect.signature(requests.Session.request).bind(None, method, url, **kwargs)
                self.calls.append({"url": url})
                if len(self.calls) >= 50:
                    raise RuntimeError("test guard: collector never stopped")
                return page([], token="again")

        c, _ = collect([])
        s = Endless([])
        c._session = s
        c.fetch()
        assert len(s.calls) < 50


class TestFailureHandling:
    @pytest.mark.parametrize("status", [401, 403, 429, 500, 204])
    def test_non_200_returns_empty_without_raising(self, collect, status):
        c, s = collect([FakeResponse(status, text="nope")])
        assert c.fetch() == [] and len(s.calls) == 1

    def test_non_200_on_later_page_keeps_earlier_items(self, collect):
        c, _ = collect([page([item(1)], "A"), FakeResponse(429, text="slow down")])
        assert [n.external_id for n in c.fetch()] == ["alpaca:1"]

    def test_non_200_is_logged_with_truncated_body(self, collect, caplog):
        c, _ = collect([FakeResponse(500, text="x" * 500)])
        with caplog.at_level("WARNING", logger=mod.log.name):
            c.fetch()
        msg = next(r.getMessage() for r in caplog.records if "HTTP 500" in r.getMessage())
        assert msg.endswith("x" * 200) and "x" * 201 not in msg

    def test_exception_returns_items_so_far(self, collect, caplog):
        c, _ = collect([page([item(1)], "A"), requests.ConnectionError("boom")])
        with caplog.at_level("WARNING", logger=mod.log.name):
            got = c.fetch()
        assert [n.external_id for n in got] == ["alpaca:1"]
        assert any("alpaca news cekilemedi" in r.getMessage() for r in caplog.records)

    def test_timeout_and_bad_json_swallowed(self, collect):
        assert collect([requests.Timeout("t")])[0].fetch() == []
        assert collect([FakeResponse(200, _RAISE)])[0].fetch() == []

    def test_non_dict_payload_swallowed(self, collect):
        assert collect([FakeResponse(200, [1, 2, 3])])[0].fetch() == []

    def test_non_dict_item_swallowed_and_discards_nothing_already_parsed(self, collect):
        # An item that is not a dict raises AttributeError inside the try: the whole
        # page's remaining items are lost but earlier pages' items survive.
        c, _ = collect([page([item(1)], "A"), page([item(2), "oops", item(3)], None)])
        assert [n.external_id for n in c.fetch()] == ["alpaca:1", "alpaca:2"]


class TestParseHelper:
    @pytest.mark.parametrize(
        "raw, expected",
        [
            ("2026-03-09T14:00:00Z", datetime(2026, 3, 9, 14, 0, tzinfo=UTC)),
            ("2026-03-09T14:00:00+00:00", datetime(2026, 3, 9, 14, 0, tzinfo=UTC)),
            ("2026-03-09T10:00:00-04:00", datetime(2026, 3, 9, 14, 0, tzinfo=UTC)),
            ("2026-03-09T15:00:00+01:00", datetime(2026, 3, 9, 14, 0, tzinfo=UTC)),
            ("2026-03-09T14:00:00", datetime(2026, 3, 9, 14, 0, tzinfo=UTC)),  # naive assumed UTC
            ("2026-03-09T14:00:00.123Z", datetime(2026, 3, 9, 14, 0, 0, 123000, tzinfo=UTC)),
            ("2026-03-09", datetime(2026, 3, 9, 0, 0, tzinfo=UTC)),
        ],
    )
    def test_formats(self, raw, expected):
        out = _parse(raw)
        assert out == expected and out.utcoffset() == timedelta(0)

    @pytest.mark.parametrize("raw", [None, "", "not a date", "2026-13-45T00:00:00Z", "yesterday"])
    def test_unparseable_is_none(self, raw):
        assert _parse(raw) is None

    def test_dst_boundary_offsets(self):
        # 2026-03-08 01:59 EST == 06:59Z ; 03:00 EDT == 07:00Z
        assert _parse("2026-03-08T01:59:00-05:00") == datetime(2026, 3, 8, 6, 59, tzinfo=UTC)
        assert _parse("2026-03-08T03:00:00-04:00") == datetime(2026, 3, 8, 7, 0, tzinfo=UTC)
