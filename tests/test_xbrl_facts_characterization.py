"""Characterization tests for src/data/xbrl_facts.py (SEC XBRL companyconcept parsing)."""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from src.data import xbrl_facts as xf
from src.data.news.edgar import EdgarUserAgentMissing
from src.data.xbrl_facts import FactBook, InstantFact, PeriodFact, XbrlFacts

UA = "Test Person test@example.com"


class Resp:
    def __init__(self, status=200, data=None):
        self.status_code = status
        self._data = data

    def json(self):
        return self._data


class Session:
    def __init__(self, by_tag):
        self.by_tag = by_tag
        self.calls = []

    def get(self, url, headers=None, timeout=None):
        self.calls.append({"url": url, "headers": headers, "timeout": timeout})
        tag = url.rsplit("/", 1)[1].removesuffix(".json")
        return self.by_tag.get(tag, Resp(404))


def _x(by_tag=None):
    x = XbrlFacts(user_agent=UA, session=Session(by_tag or {}))
    x._limiter = SimpleNamespace(acquire=lambda: None)
    return x


def _row(start, end, filed, val, fy=None, form="10-K"):
    row = {"end": end, "filed": filed, "val": val, "form": form}
    if start:
        row["start"] = start
    if fy is not None:
        row["fy"] = fy
    return row


def _payload(rows, unit="USD"):
    return {"units": {unit: rows}}


# --- client --------------------------------------------------------------


def test_requires_ua_with_email():
    with pytest.raises(EdgarUserAgentMissing):
        XbrlFacts(env={})
    with pytest.raises(EdgarUserAgentMissing):
        XbrlFacts(user_agent="nope", env={})
    assert XbrlFacts(env={"EDGAR_USER_AGENT": UA}).user_agent == UA


def test_http_session_lazy_default():
    import requests

    assert isinstance(XbrlFacts(user_agent=UA)._http(), requests.Session)


def test_concept_tags_cover_instant_and_period_sets():
    assert xf.INSTANT_CONCEPTS <= set(xf.CONCEPT_TAGS)
    assert not ({"revenue", "net_income", "cogs", "operating_cash_flow"} & xf.INSTANT_CONCEPTS)


# --- period parsing ------------------------------------------------------


def test_period_parse_types_and_sorting():
    rows = [
        _row("2022-01-01", "2022-12-31", "2023-02-15", 200, fy=2022),
        _row("2021-01-01", "2021-12-31", "2022-02-15", "100.5", fy=2021),
    ]
    facts = _x()._parse_period("AAPL", "revenue", _payload(rows))
    assert [f.value for f in facts] == [100.5, 200.0]
    assert all(isinstance(f.value, float) for f in facts)
    assert facts[0].fiscal_year == 2021 and facts[0].form == "10-K" and facts[0].ticker == "AAPL"


def test_period_dedupe_keeps_earliest_filed_as_of_decision_time():
    """Restated value filed later must not replace the originally-published one."""
    rows = [
        _row("2021-01-01", "2021-12-31", "2023-02-15", 999, fy=2022),  # comparative column, later
        _row("2021-01-01", "2021-12-31", "2022-02-15", 100, fy=2021),  # original
        _row("2021-01-01", "2021-12-31", "2024-02-15", 555, fy=2023),
    ]
    (fact,) = _x()._parse_period("A", "revenue", _payload(rows))
    assert fact.value == 100 and fact.filed == date(2022, 2, 15) and fact.fiscal_year == 2021


def test_period_dedupe_key_is_start_end_not_fiscal_year():
    rows = [
        _row("2021-01-01", "2021-12-31", "2022-02-15", 1, fy=2021),
        _row("2021-01-01", "2021-03-31", "2021-05-01", 2, fy=2021, form="10-Q"),
    ]
    assert len(_x()._parse_period("A", "revenue", _payload(rows))) == 2


def test_period_skips_incomplete_rows_and_bad_dates_keeps_zero():
    rows = [
        _row(None, "2021-12-31", "2022-02-15", 1),  # no start
        _row("2021-01-01", "", "2022-02-15", 1),
        _row("2021-01-01", "2021-12-31", "", 1),
        _row("2021-01-01", "2021-12-31", "2022-02-15", None),
        _row("2021-01-01", "2021-12-31", "bad", 1),
        _row("2020-01-01", "2020-12-31", "2021-02-15", 0, fy=None),  # zero is a valid value
    ]
    (fact,) = _x()._parse_period("A", "net_income", _payload(rows))
    assert fact.value == 0.0 and fact.fiscal_year == 2020  # fy falls back to end.year


def test_period_flags_annual_vs_quarterly_vs_ytd():
    mk = lambda s, e: PeriodFact("A", "revenue", 1.0, s, e, e, 2021, "10-K")  # noqa: E731
    annual = mk(date(2021, 1, 1), date(2021, 12, 31))
    q = mk(date(2021, 1, 1), date(2021, 3, 31))
    ytd9 = mk(date(2021, 1, 1), date(2021, 9, 30))
    assert annual.is_annual and not annual.is_quarterly
    assert q.is_quarterly and not q.is_annual
    assert not ytd9.is_annual and not ytd9.is_quarterly  # 9-month YTD matches neither
    assert annual.duration_days == 364


def test_period_53_week_year_is_still_annual():
    f = PeriodFact(
        "A", "revenue", 1.0, date(2020, 9, 27), date(2021, 10, 2), date(2021, 11, 1), 2021, "10-K"
    )
    assert f.duration_days == 370 and f.is_annual


# --- instant parsing -----------------------------------------------------


def test_instant_parse_dedupe_earliest_and_skips_bad_rows():
    rows = [
        _row(None, "2021-12-31", "2023-02-01", 9, fy=2022),
        _row(None, "2021-12-31", "2022-02-01", 5, fy=2021),
        _row(None, "", "2022-02-01", 1),
        _row(None, "2020-12-31", "", 1),
        _row(None, "2019-12-31", "2020-02-01", None),
        _row(None, "xx", "2020-02-01", 1),
        _row(None, "2020-12-31", "2021-02-01", 3),
    ]
    facts = _x()._parse_instant("A", "assets", _payload(rows))
    assert [(f.as_of, f.value) for f in facts] == [
        (date(2020, 12, 31), 3.0),
        (date(2021, 12, 31), 5.0),
    ]
    assert facts[0].fiscal_year == 2020  # fy missing -> as_of.year


def test_rows_prefers_usd_then_shares_then_first_unit_then_empty():
    usd, sh = [{"v": 1}], [{"v": 2}]
    assert _x()._rows({"units": {"shares": sh, "USD": usd}}) == usd
    assert _x()._rows({"units": {"shares": sh}}) == sh
    assert _x()._rows({"units": {"EUR": [{"v": 3}]}}) == [{"v": 3}]
    assert _x()._rows({"units": {}}) == []
    assert _x()._rows({}) == []


# --- fetch ---------------------------------------------------------------


def test_fetch_zero_pads_cik_sends_ua_and_falls_back_across_tags():
    by_tag = {
        # first revenue tag 404 -> second tag has data
        "RevenueFromContractWithCustomerExcludingAssessedTax": Resp(
            data=_payload([_row("2021-01-01", "2021-12-31", "2022-02-15", 10)])
        ),
        "Assets": Resp(data=_payload([_row(None, "2021-12-31", "2022-02-15", 77)])),
    }
    x = _x(by_tag)
    book = x.fetch("AAPL", "320193", concepts=["revenue", "assets"])
    assert [f.value for f in book.periods["revenue"]] == [10.0]
    assert [f.value for f in book.instants["assets"]] == [77.0]
    urls = [c["url"] for c in x._session.calls]
    assert urls[0].endswith("/CIK0000320193/us-gaap/Revenues.json")
    assert urls[1].endswith("/RevenueFromContractWithCustomerExcludingAssessedTax.json")
    assert all(c["headers"]["User-Agent"] == UA for c in x._session.calls)


def test_fetch_stops_at_first_tag_with_data_and_skips_empty_tag_payloads():
    by_tag = {
        "NetIncomeLoss": Resp(data=_payload([])),  # 200 but empty -> try next tag
        "ProfitLoss": Resp(data=_payload([_row("2021-01-01", "2021-12-31", "2022-02-15", 4)])),
    }
    x = _x(by_tag)
    book = x.fetch("A", "1", concepts=["net_income"])
    assert book.periods["net_income"][0].value == 4.0
    assert len(x._session.calls) == 2


def test_fetch_unknown_concept_and_no_data_yield_empty_book():
    x = _x()
    book = x.fetch("A", "1", concepts=["bogus", "equity"])
    assert book.periods == {} and book.instants == {}
    assert len(x._session.calls) == 1  # bogus makes no request, equity has one tag


def test_fetch_default_requests_every_concept():
    x = _x()
    x.fetch("A", "1")
    expected = sum(len(t) for t in xf.CONCEPT_TAGS.values())
    assert len(x._session.calls) == expected


# --- FactBook ------------------------------------------------------------


def _book():
    book = FactBook("A")
    book.periods["revenue"] = [
        PeriodFact(
            "A",
            "revenue",
            100,
            date(2020, 1, 1),
            date(2020, 12, 31),
            date(2021, 2, 20),
            2020,
            "10-K",
        ),
        PeriodFact(
            "A", "revenue", 25, date(2021, 1, 1), date(2021, 3, 31), date(2021, 5, 1), 2021, "10-Q"
        ),
        PeriodFact(
            "A",
            "revenue",
            130,
            date(2021, 1, 1),
            date(2021, 12, 31),
            date(2022, 2, 20),
            2021,
            "10-K",
        ),
    ]
    book.instants["assets"] = [
        InstantFact("A", "assets", 2.0, date(2021, 12, 31), date(2022, 2, 20), 2021, "10-K"),
        InstantFact("A", "assets", 1.0, date(2020, 12, 31), date(2021, 2, 20), 2020, "10-K"),
    ]
    return book


def test_annual_periods_excludes_quarters_and_sorts():
    assert [f.value for f in _book().annual_periods("revenue")] == [100, 130]
    assert _book().annual_periods("nope") == []


def test_instants_sorted_by_as_of():
    assert [f.value for f in _book().instants_sorted("assets")] == [1.0, 2.0]


def test_visible_at_hides_unfiled_data_and_is_inclusive_of_filing_day():
    b = _book()
    jan = b.visible_at(date(2022, 1, 15))  # FY2021 numbers not yet filed
    assert [f.value for f in jan.annual_periods("revenue")] == [100]
    assert [f.value for f in jan.instants_sorted("assets")] == [1.0]
    day = b.visible_at(date(2022, 2, 20))
    assert [f.value for f in day.annual_periods("revenue")] == [100, 130]  # same-day filing visible
    assert b.visible_at(date(2022, 2, 19)).latest_annual("revenue").value == 100
    assert jan.ticker == "A"


def test_visible_at_returns_copy_and_does_not_mutate_original():
    b = _book()
    b.visible_at(date(2000, 1, 1))
    assert len(b.periods["revenue"]) == 3
    assert b.visible_at(date(2000, 1, 1)).periods["revenue"] == []


def test_latest_annual_and_instant_respect_before_by_filed_date_not_period_end():
    b = _book()
    assert b.latest_annual("revenue").value == 130
    # FY2021 period ended 2021-12-31 but was FILED 2022-02-20: not available 2022-01-31
    assert b.latest_annual("revenue", before=date(2022, 1, 31)).value == 100
    assert b.latest_annual("revenue", before=date(2020, 1, 1)) is None
    assert b.latest_instant("assets").value == 2.0
    assert b.latest_instant("assets", before=date(2022, 1, 31)).value == 1.0
    assert b.latest_instant("zzz") is None and b.latest_annual("zzz") is None


@settings(deadline=None, max_examples=40, database=None)
@given(st.integers(0, 1500), st.integers(0, 1500))
def test_visible_at_is_monotonic_and_never_leaks_future_filings(a, b):
    base = date(2020, 1, 1)
    d1, d2 = base + timedelta(days=min(a, b)), base + timedelta(days=max(a, b))
    book = _book()
    v1, v2 = book.visible_at(d1), book.visible_at(d2)
    for c in book.periods:
        assert all(f.filed <= d1 for f in v1.periods[c])
        assert len(v1.periods[c]) <= len(v2.periods[c])
    for c in book.instants:
        assert all(f.filed <= d1 for f in v1.instants[c])
        assert len(v1.instants[c]) <= len(v2.instants[c])
