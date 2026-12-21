"""Characterization: SEC fundamentals (SUE), universe filters, insider_cluster.

No network: the SEC session is a fake. File I/O only under tmp_path.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from src.config.schema import Regime
from src.core.types import Direction, MarketContext
from src.data import fundamentals as fund
from src.data import universe as uni
from src.data.fundamentals import (
    SUE_CLIP,
    EarningsSurprise,
    QuarterlyEps,
    SecFundamentals,
    SurpriseBook,
    _match_year_ago,
    compute_surprises,
    load_surprise_book,
    load_surprises,
)
from src.data.news.edgar import EdgarUserAgentMissing
from src.data.universe import Universe, UniverseEntry
from src.strategies.insider_cluster import InsiderCluster, InsiderClusterParams

UA = "test bot test@example.com"

# ---------------------------------------------------------------- SecFundamentals


class _Resp:
    def __init__(self, status=200, payload=None):  # noqa: ANN001
        self.status_code, self._p = status, payload

    def json(self):  # noqa: ANN201
        return self._p


class _Sess:
    def __init__(self, by_tag: dict[str, _Resp]) -> None:
        self.by_tag, self.urls, self.headers = by_tag, [], []

    def get(self, url, headers=None, timeout=None):  # noqa: ANN001, ANN201
        self.urls.append(url)
        self.headers.append(headers)
        for tag, resp in self.by_tag.items():
            if f"/{tag}.json" in url:
                return resp
        return _Resp(404)


def _sec(session) -> SecFundamentals:  # noqa: ANN001
    s = SecFundamentals(user_agent=UA, session=session, env={})
    s._limiter.acquire = lambda: None
    return s


def _row(start, end, filed, val, fy=2024, fp="Q1", form="10-Q"):  # noqa: ANN001
    return {
        "start": start,
        "end": end,
        "filed": filed,
        "val": val,
        "fy": fy,
        "fp": fp,
        "form": form,
    }


@pytest.mark.parametrize("ua", [None, "", "no-email-here"])
def test_user_agent_required_with_email(ua):  # noqa: ANN001
    with pytest.raises(EdgarUserAgentMissing):
        SecFundamentals(user_agent=ua, env={})


def test_user_agent_falls_back_to_env():
    assert SecFundamentals(env={"EDGAR_USER_AGENT": UA}).user_agent == UA


def test_http_lazily_creates_session():
    s = SecFundamentals(user_agent=UA, env={})
    assert s._http() is s._http()


def test_parse_filters_ytd_non_quarter_and_malformed_rows():
    payload = {
        "units": {
            "USD/shares": [
                _row("2024-01-01", "2024-03-31", "2024-05-01", 1.0),  # quarter ok
                _row("2024-01-01", "2024-09-30", "2024-11-01", 3.0, fp="Q3"),  # 9M YTD: dropped
                _row("2024-01-01", "2024-12-31", "2025-02-01", 4.0, fp="FY"),  # annual: dropped
                _row("2024-04-01", "2024-06-30", "2024-08-01", None, fp="Q2"),  # no value
                _row("2024-04-01", "2024-06-30", "2024-08-01", 1.0, fp="FY"),  # not a Q* period
                _row("2024-04-01", "2024-06-30", "2024-08-01", 1.0, fp=""),  # empty fp
                _row("2024-04-01", "2024-06-30", "2024-08-01", 1.0, fy=None),  # no fy
                {
                    "start": "bad",
                    "end": "2024-06-30",
                    "filed": "2024-08-01",
                    "val": 1,
                    "fy": 1,
                    "fp": "Q2",
                },
                {"end": "2024-06-30", "filed": "2024-08-01", "val": 1},  # no start
                {
                    "start": "2024-04-01",
                    "end": "2024-06-30",
                    "val": 1,
                    "fy": 1,
                    "fp": "Q2",
                },  # no filed
            ]
        }
    }
    recs = _sec(_Sess({}))._parse("T", payload)
    assert [(r.period_end, r.eps) for r in recs] == [(date(2024, 3, 31), 1.0)]


def test_parse_span_boundaries_80_and_100_days_inclusive():
    end = date(2024, 6, 30)
    rows = [
        _row((end - timedelta(days=d)).isoformat(), end.isoformat(), "2024-08-01", 1.0, fp=f"Q{i}")
        for i, d in enumerate([79, 80, 100, 101], start=1)
    ]
    recs = _sec(_Sess({}))._parse("T", {"units": {"USD/shares": rows}})
    # 80 and 100 days survive; 79 and 101 do not.
    assert sorted((r.period_end - r.period_start).days for r in recs) == [80, 100]


def test_parse_dedupes_by_economic_period_keeping_earliest_filing():
    payload = {
        "units": {
            "USD/shares": [
                _row(
                    "2024-12-29", "2025-03-29", "2026-05-02", 2.0, fy=2026, fp="Q2"
                ),  # later comparative copy
                _row(
                    "2024-12-29", "2025-03-29", "2025-05-02", 1.9, fy=2025, fp="Q2"
                ),  # original filing
            ]
        }
    }
    (rec,) = _sec(_Sess({}))._parse("AAPL", payload)
    assert rec.filed == date(2025, 5, 2) and rec.eps == 1.9 and rec.fiscal_year == 2025


def test_parse_accepts_non_usd_per_share_unit_key_and_sorts():
    payload = {
        "units": {
            "EUR/shares": [
                _row("2024-04-01", "2024-06-30", "2024-08-01", 2.0, fp="Q2"),
                _row("2024-01-01", "2024-03-31", "2024-05-01", 1.0),
            ]
        }
    }
    recs = _sec(_Sess({}))._parse("T", payload)
    assert [r.eps for r in recs] == [1.0, 2.0]
    assert _sec(_Sess({}))._parse("T", {}) == []


def test_quarterly_eps_tries_tags_in_order_and_zero_pads_cik():
    good = _Resp(
        200, {"units": {"USD/shares": [_row("2024-01-01", "2024-03-31", "2024-05-01", 1.0)]}}
    )
    s = _Sess(
        {
            "EarningsPerShareDiluted": _Resp(404),
            "EarningsPerShareBasicAndDiluted": _Resp(200, {"units": {}}),  # empty -> next
            "EarningsPerShareBasic": good,
        }
    )
    recs = _sec(s).quarterly_eps("T", "320193")
    assert len(recs) == 1
    assert len(s.urls) == 3 and "CIK0000320193" in s.urls[0]
    assert s.headers[0]["User-Agent"] == UA


def test_quarterly_eps_returns_empty_when_nothing_found():
    assert _sec(_Sess({})).quarterly_eps("T", "1") == []


# ---------------------------------------------------------------- SUE math


def _q(year: int, quarter: int, eps: float, filed_offset: int = 30) -> QuarterlyEps:
    month, day = {1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}[quarter]
    end = date(year, month, day)
    return QuarterlyEps(
        "T",
        year,
        f"Q{quarter}",
        end - timedelta(days=90),
        end,
        end + timedelta(days=filed_offset),
        eps,
        "10-Q",
    )


def _series(n_years=4, seed=3, scale=1.0, last: float | None = None) -> list[QuarterlyEps]:
    rng = np.random.default_rng(seed)
    recs = [
        _q(2018 + y, q, scale * (1.0 + 0.1 * q + rng.normal(0, 0.2)))
        for y in range(n_years)
        for q in (1, 2, 3, 4)
    ]
    if last is not None:
        recs.append(_q(2018 + n_years, 1, last))
    return recs


def test_sue_formula_exact():
    recs = _series(last=4.0)
    surprises = compute_surprises(recs, min_history=4)
    last = surprises[-1]
    prior = [s.surprise for s in surprises[:-1]]
    # Rebuild the history the way the function does: all earlier surprises (incl. skipped).
    by_end = sorted(recs, key=lambda r: r.period_end)
    hist = [r.eps - _match_year_ago(by_end, r).eps for r in by_end if _match_year_ago(by_end, r)]
    sigma = float(np.std(hist[:-1][-12:], ddof=1))
    assert last.surprise == pytest.approx(4.0 - by_end[-5].eps)
    assert last.sue == pytest.approx(min(SUE_CLIP, last.surprise / sigma))
    assert prior and last.history_size == len(hist) - 1


def test_sue_sign_follows_surprise_sign():
    base = _series()
    year_ago = base[0].eps  # Q1 of the first year ... last Q1 is base[12]
    last_year_q1 = [r for r in base if r.fiscal_period == "Q1"][-1].eps
    up = compute_surprises(base + [_q(2022, 1, last_year_q1 + 1.0)], min_history=4)[-1]
    down = compute_surprises(base + [_q(2022, 1, last_year_q1 - 1.0)], min_history=4)[-1]
    assert up.sue > 0 and up.is_positive and up.magnitude == up.sue
    assert down.sue < 0 and not down.is_positive
    assert year_ago is not None


def test_sue_is_scale_invariant_when_above_floor():
    a = compute_surprises(_series(scale=1.0, last=4.0), min_history=4)[-1]
    b = compute_surprises(_series(scale=5.0, last=20.0), min_history=4)[-1]
    assert a.sue == pytest.approx(b.sue, rel=1e-6)
    assert b.surprise == pytest.approx(a.surprise * 5.0)


def test_sue_never_uses_future_records():
    """No look-ahead: appending later data cannot change earlier SUEs."""
    short = compute_surprises(_series(), min_history=4)
    longer = compute_surprises(_series(last=9.0), min_history=4)
    for s, l_ in zip(short, longer[: len(short)], strict=True):
        assert (s.period_end, s.sue) == (l_.period_end, l_.sue)


def test_sue_clipped_symmetrically():
    base = _series()
    q1 = [r for r in base if r.fiscal_period == "Q1"][-1].eps
    big_up = compute_surprises(base + [_q(2022, 1, q1 + 8.0)], min_history=4)[-1]
    big_dn = compute_surprises(base + [_q(2022, 1, q1 - 8.0)], min_history=4)[-1]
    assert big_up.sue == SUE_CLIP and big_dn.sue == -SUE_CLIP


def test_extreme_eps_is_dropped_by_scale_relative_sigma_floor():
    """Pinned: the floor scales with the CURRENT eps, so an absurd print (eps 500)
    raises the floor above sigma and the surprise is silently skipped, not clipped."""
    base = _series()
    out = compute_surprises(base + [_q(2022, 1, 500.0)], min_history=4)
    assert out[-1].period_end < date(2022, 3, 31)


def test_filed_date_carried_through_not_period_end():
    recs = _series(last=3.0)
    recs[-1] = _q(2022, 1, 3.0, filed_offset=42)
    last = compute_surprises(recs, min_history=4)[-1]
    assert last.filed == recs[-1].period_end + timedelta(days=42)
    assert last.eps_year_ago == [r for r in recs if r.fiscal_period == "Q1"][-2].eps


def test_zero_variance_history_emits_nothing():
    flat = [_q(2018 + y, q, 1.0) for y in range(4) for q in (1, 2, 3, 4)]
    assert compute_surprises(flat, min_history=3) == []


def test_unsorted_input_is_sorted_by_period_end():
    recs = _series(last=4.0)
    assert [s.period_end for s in compute_surprises(list(reversed(recs)), min_history=4)] == [
        s.period_end for s in compute_surprises(recs, min_history=4)
    ]


def test_missing_quarter_does_not_mismatch_year_ago():
    recs = [r for r in _series(last=4.0) if not (r.fiscal_year == 2020 and r.fiscal_period == "Q2")]
    target = recs[-1]
    ya = _match_year_ago(sorted(recs, key=lambda r: r.period_end), target)
    assert ya.period_end == date(2021, 3, 31)  # index arithmetic would have picked Q2 2020


def test_match_year_ago_tolerance_and_none():
    recs = [_q(2020, 1, 1.0)]
    assert _match_year_ago(recs, _q(2021, 1, 2.0)).period_end == date(2020, 3, 31)
    assert _match_year_ago(recs, _q(2021, 3, 2.0)) is None  # 6 months apart
    assert _match_year_ago([], _q(2021, 1, 2.0)) is None
    # Same-or-later period_end is never a "year ago".
    assert _match_year_ago([_q(2021, 1, 1.0)], _q(2021, 1, 2.0)) is None


@settings(deadline=None, max_examples=30)
@given(shift=st.floats(min_value=-3, max_value=3, allow_nan=False))
def test_sue_always_finite_and_bounded(shift):  # noqa: ANN001
    out = compute_surprises(_series(last=2.0 + shift), min_history=4)
    assert all(np.isfinite(s.sue) and abs(s.sue) <= SUE_CLIP for s in out)


# ---------------------------------------------------------------- SurpriseBook


def _es(ticker="T", filed=date(2026, 3, 1), sue=1.0) -> EarningsSurprise:
    return EarningsSurprise(
        ticker, 2026, "Q1", filed - timedelta(days=30), filed, 1.0, 0.8, 0.2, sue, 8
    )


def test_nearest_exact_and_window_boundaries():
    book = SurpriseBook()
    book.add_many([_es(filed=date(2026, 3, 10))])
    assert book.nearest("T", date(2026, 3, 10), window_days=0) is not None
    assert book.nearest("T", date(2026, 3, 11), window_days=0) is None
    assert book.nearest("T", date(2026, 3, 15)) is not None  # +5 inclusive
    assert book.nearest("T", date(2026, 3, 16)) is None
    assert book.nearest("T", date(2026, 3, 5)) is not None  # -5 inclusive
    assert book.nearest("NOPE", date(2026, 3, 10)) is None


def test_nearest_with_window_returns_surprise_filed_after_query_date():
    """Pinned: the window is two-sided, so a filing up to `window_days` in the future
    is returned (look-ahead if a caller passes a decision date). Live callers pass
    window_days=0 (src/orchestrator.py:1548), which is safe."""
    book = SurpriseBook()
    book.add_many([_es(filed=date(2026, 3, 12))])
    assert book.nearest("T", date(2026, 3, 10), window_days=5) is not None
    assert book.nearest("T", date(2026, 3, 10), window_days=0) is None


@pytest.mark.xfail(
    strict=True,
    reason=(
        "BUG (low impact): src/data/fundamentals.py:nearest returns the FIRST surprise "
        "inside the window, not the closest one, despite the docstring. Live callers use "
        "window_days=0 so ties cannot occur there."
    ),
)
def test_nearest_returns_closest_not_first():
    book = SurpriseBook()
    far, near = _es(filed=date(2026, 3, 5), sue=1.0), _es(filed=date(2026, 3, 9), sue=2.0)
    book.add_many([far, near])
    assert book.nearest("T", date(2026, 3, 9), window_days=5) is near


def test_book_stats_and_deciles():
    empty = SurpriseBook()
    assert empty.stats() == {
        "semboller": 0,
        "surprizler": 0,
        "medyan_sue": 0.0,
        "pozitif_oran": 0.0,
    }
    assert empty.sue_deciles() == []
    book = SurpriseBook()
    book.add_many(
        [_es("A", date(2026, 1, 1) + timedelta(days=i), float(i - 10)) for i in range(25)]
    )
    book.add_many([_es("B", date(2026, 1, 1), float("nan"))])
    st_ = book.stats()
    assert st_["semboller"] == 2 and st_["surprizler"] == 26
    assert st_["medyan_sue"] == pytest.approx(2.0)  # median(-10..14), nan excluded
    assert st_["pozitif_oran"] == pytest.approx(14 / 25)  # 1..14 positive
    dec = book.sue_deciles()
    assert len(dec) == 9 and dec == sorted(dec)
    short = SurpriseBook()
    short.add_many([_es("A", sue=float(i)) for i in range(19)])
    assert short.sue_deciles() == []  # needs >= 20 finite values


# ---------------------------------------------------------------- load_surprises


def _json_row(**kw):  # noqa: ANN003, ANN202
    base = {
        "ticker": "AAPL",
        "fiscal_year": 2025,
        "fiscal_period": "Q1",
        "period_end": "2025-03-31",
        "filed": "2025-05-01",
        "eps": 1.5,
        "eps_year_ago": 1.2,
        "surprise": 0.3,
        "sue": 1.1,
        "history_size": 8,
    }
    base.update(kw)
    return base


def test_load_surprises_missing_file_names_remedy(tmp_path):  # noqa: ANN001
    with pytest.raises(FileNotFoundError, match="download_fundamentals"):
        load_surprises(tmp_path / "nope.json")


def test_load_surprises_dict_payload_skips_broken_rows(tmp_path):  # noqa: ANN001
    p = tmp_path / "s.json"
    p.write_text(
        json.dumps(
            {
                "surprizler": [
                    _json_row(),
                    _json_row(filed="not-a-date"),
                    {"ticker": "X"},
                    _json_row(
                        ticker="MSFT", fiscal_year=None, fiscal_period=None, history_size=None
                    ),
                ]
            }
        )
    )
    out = load_surprises(p)
    assert [s.ticker for s in out] == ["AAPL", "MSFT"]
    assert out[1].fiscal_year == 0 and out[1].fiscal_period == "" and out[1].history_size == 0
    assert out[0].filed == date(2025, 5, 1) and out[0].sue == 1.1


def test_load_surprises_list_payload_and_book(tmp_path):  # noqa: ANN001
    p = tmp_path / "s.json"
    p.write_text(json.dumps([_json_row(), _json_row(ticker="MSFT")]))
    assert len(load_surprises(p)) == 2
    book = load_surprise_book(p)
    assert set(book.by_ticker) == {"AAPL", "MSFT"}


def test_load_surprises_default_path_points_at_data_dir():
    assert fund.DEFAULT_SURPRISES_PATH.name == "earnings_surprises.json"
    assert fund.DEFAULT_SURPRISES_PATH.parent.name == "data"


# ---------------------------------------------------------------- Universe


def _write_yaml(tmp_path, text):  # noqa: ANN001, ANN202
    p = tmp_path / "universe.yaml"
    p.write_text(text)
    return p


YAML = """
benchmarks: [SPY, QQQ]
sectors:
  tech: [AAPL, MSFT]
  energy: [XOM]
"""


def test_from_yaml_builds_entries_and_accessors(tmp_path):  # noqa: ANN001
    u = Universe.from_yaml(_write_yaml(tmp_path, YAML))
    assert len(u) == 3 and u.tickers == ["AAPL", "MSFT", "XOM"]
    assert u.benchmarks == ["SPY", "QQQ"] and u.benchmarks is not u._benchmarks
    assert u.sector_of("XOM") == "energy" and u.sector_of("ZZZ") is None
    assert u.sectors() == {"tech": ["AAPL", "MSFT"], "energy": ["XOM"]}


def test_from_yaml_empty_file(tmp_path):  # noqa: ANN001
    u = Universe.from_yaml(_write_yaml(tmp_path, ""))
    assert len(u) == 0 and u.benchmarks == []


def _history(tmp_path, snapshots):  # noqa: ANN001, ANN202
    p = tmp_path / "hist.json"
    p.write_text(json.dumps({"snapshots": snapshots}))
    return p


def test_index_history_includes_delisted_names_survivorship(tmp_path, monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(uni, "UNIVERSE_FILE", _write_yaml(tmp_path, YAML))
    hist = _history(tmp_path, [{"tickers": ["AAPL", "ENRN"]}, {"tickers": ["AAPL", "NEWCO"]}])
    u = Universe.from_index_history(hist)
    assert u.tickers == ["AAPL", "ENRN", "NEWCO"]  # sorted union
    assert u.sector_of("AAPL") == "tech"  # sector from yaml
    assert u.sector_of("ENRN") == "unknown"
    assert u.benchmarks == ["SPY", "QQQ"]


def test_index_history_without_yaml_sectors(tmp_path):  # noqa: ANN001
    u = Universe.from_index_history(
        _history(tmp_path, [{"tickers": ["B", "A"]}, {}]), sectors_from_yaml=False
    )
    assert u.tickers == ["A", "B"] and u.benchmarks == []
    assert u.sector_of("A") == "unknown"


def test_index_history_tolerates_missing_yaml(tmp_path, monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(uni, "UNIVERSE_FILE", tmp_path / "missing.yaml")
    with pytest.raises(FileNotFoundError):  # benchmarks lookup still needs it
        Universe.from_index_history(_history(tmp_path, [{"tickers": ["A"]}]))


def test_index_history_missing_file_message(tmp_path):  # noqa: ANN001
    with pytest.raises(FileNotFoundError, match="build_index_history"):
        Universe.from_index_history(tmp_path / "nope.json")


@pytest.fixture
def liquid_universe() -> Universe:
    names = ["AAPL", "CHEAP", "PRICEY", "THIN", "NOEPIC", "NOSTATS", "EDGE_LO", "EDGE_HI"]
    return Universe([UniverseEntry(t, "s") for t in names], [])


@pytest.fixture
def liquid_stats() -> dict:
    return {
        "AAPL": {"price": 100, "dollar_volume": 5e7},
        "CHEAP": {"price": 1.0, "dollar_volume": 5e7},
        "PRICEY": {"price": 5000, "dollar_volume": 5e7},
        "THIN": {"price": 100, "dollar_volume": 10},
        "NOEPIC": {"price": 100, "dollar_volume": 5e7},
        "EDGE_LO": {"price": 5.0, "dollar_volume": 1e6},
        "EDGE_HI": {"price": 500.0, "dollar_volume": 1e6},
        "EMPTY_ENTRY": {},
    }


@pytest.fixture
def ucfg(config):  # noqa: ANN001
    return config.universe.model_copy(
        update={
            "price_min_usd": 5.0,
            "price_max_usd": 500.0,
            "min_daily_volume_usd": 1e6,
            "max_symbols_scanned": 100,
            "require_tradable_epic": True,
        }
    )


def test_filter_liquid_all_filters_inclusive_bounds(liquid_universe, liquid_stats, ucfg):  # noqa: ANN001
    tradable = {"AAPL", "CHEAP", "PRICEY", "THIN", "NOSTATS", "EDGE_LO", "EDGE_HI"}
    out = liquid_universe.filter_liquid(ucfg, liquid_stats, tradable)
    assert out == ["AAPL", "EDGE_LO", "EDGE_HI"]  # NOEPIC untradable, NOSTATS unknown -> out


def test_filter_liquid_tradable_none_returns_empty_not_everything(
    liquid_universe, liquid_stats, ucfg
):  # noqa: ANN001
    assert liquid_universe.filter_liquid(ucfg, liquid_stats, None) == []


def test_filter_liquid_epic_not_required_ignores_tradable(liquid_universe, liquid_stats, ucfg):  # noqa: ANN001
    cfg = ucfg.model_copy(update={"require_tradable_epic": False})
    out = liquid_universe.filter_liquid(cfg, liquid_stats, None)
    assert "NOEPIC" in out and "NOSTATS" not in out and "CHEAP" not in out


def test_filter_liquid_truncates_to_max_symbols(liquid_universe, liquid_stats, ucfg):  # noqa: ANN001
    cfg = ucfg.model_copy(update={"require_tradable_epic": False, "max_symbols_scanned": 2})
    assert liquid_universe.filter_liquid(cfg, liquid_stats) == ["AAPL", "NOEPIC"]


def test_filter_liquid_missing_price_defaults_to_zero_and_is_dropped(ucfg):  # noqa: ANN001
    u = Universe([UniverseEntry("A", "s")], [])
    assert u.filter_liquid(ucfg, {"A": {"dollar_volume": 9e9}}, {"A"}) == []


# ---------------------------------------------------------------- insider_cluster


def _ctx(extras=None, atr=2.0, price=100.0, ticker="AAPL") -> MarketContext:  # noqa: ANN001
    decision = pd.Series({"atr_14": atr} if atr is not None else {}, dtype=float)
    return MarketContext(
        ticker=ticker,
        ts=datetime(2026, 3, 3, 16, 0, tzinfo=UTC),
        decision=decision,
        regime=Regime.TREND,
        reference_price=price,
        extras=extras if extras is not None else {},
    )


def _extras(buyers=1, days=0) -> dict:  # noqa: ANN001
    return {"insider_buyers": buyers, "insider_days_since_filing": days}


def test_metadata():
    s = InsiderCluster()
    assert s.name == "insider_cluster" and s.version() == "0.2.0"
    assert s.max_confidence() == 0.70
    assert s.active_regimes() == {Regime.TREND, Regime.RANGE, Regime.HIGH_VOL}
    assert s.params.min_buyers == 1 and s.params.max_days_since_filing == 5


def test_signal_fields_long_atr_stop_and_derived_target():
    sig = InsiderCluster().evaluate(_ctx(_extras(1, 2)))
    assert sig.direction is Direction.LONG
    assert sig.entry_price == 100.0
    assert sig.stop_price == pytest.approx(100.0 - 3.0 * 2.0)
    assert sig.target_price == pytest.approx(100.0 * (1 + 0.00934 * 2))
    assert sig.confidence == 0.50 and sig.max_holding_days == 10.0
    assert sig.expected_return_pct == InsiderCluster.MEASURED_RETURN_10D
    assert sig.features["insider_days_since_filing"] == 2.0 and sig.features["atr"] == 2.0


@pytest.mark.parametrize(
    "extras",
    [
        {},
        {"insider_buyers": None, "insider_days_since_filing": 1},
        {"insider_buyers": 1},
        {"insider_days_since_filing": 1},
        {"insider_buyers": 1, "insider_days_since_filing": None},
    ],
)
def test_missing_inputs_produce_no_signal(extras):  # noqa: ANN001
    assert InsiderCluster().evaluate(_ctx(extras)) is None


@pytest.mark.parametrize("bad", ["abc", [], {}, float("nan")])
def test_unparseable_inputs_produce_no_signal(bad):  # noqa: ANN001
    assert (
        InsiderCluster().evaluate(_ctx({"insider_buyers": bad, "insider_days_since_filing": 1}))
        is None
    )
    assert (
        InsiderCluster().evaluate(_ctx({"insider_buyers": 1, "insider_days_since_filing": bad}))
        is None
    )


def test_zero_buyers_means_looked_and_found_nothing():
    assert InsiderCluster().evaluate(_ctx(_extras(0, 1))) is None


def test_string_numbers_are_coerced():
    assert (
        InsiderCluster().evaluate(_ctx({"insider_buyers": "1", "insider_days_since_filing": "3"}))
        is not None
    )


@pytest.mark.parametrize(
    ("days", "expected"), [(0, True), (4, True), (5, True), (6, False), (45, False)]
)
def test_filing_window_boundary_is_inclusive_at_max_days(days, expected):  # noqa: ANN001
    assert (InsiderCluster().evaluate(_ctx(_extras(1, days))) is not None) is expected


def test_window_follows_params():
    wide = InsiderCluster(InsiderClusterParams(max_days_since_filing=45))
    assert wide.evaluate(_ctx(_extras(1, 45))) is not None
    assert wide.evaluate(_ctx(_extras(1, 46))) is None


@pytest.mark.xfail(
    strict=True,
    reason=(
        "BUG (defense-in-depth gap): src/strategies/insider_cluster.py:~193 only checks "
        "days_since > max, so a NEGATIVE days_since_filing (filing dated in the future = "
        "look-ahead) produces a signal. Live caller (orchestrator.py:1566) derives it from "
        "non-negative offsets, so no live impact today."
    ),
)
def test_future_dated_filing_must_not_signal():
    assert InsiderCluster().evaluate(_ctx(_extras(1, -3))) is None


def test_min_buyers_param_and_confidence_ramp_with_cap():
    s = InsiderCluster(InsiderClusterParams(min_buyers=2))
    assert s.evaluate(_ctx(_extras(1, 0))) is None
    assert s.evaluate(_ctx(_extras(2, 0))).confidence == pytest.approx(0.50)
    assert s.evaluate(_ctx(_extras(3, 0))).confidence == pytest.approx(0.55)
    assert s.evaluate(_ctx(_extras(50, 0))).confidence == 0.70  # saturates


@pytest.mark.parametrize("price", [0.0, -5.0])
def test_non_positive_reference_price_no_signal(price):  # noqa: ANN001
    assert InsiderCluster().evaluate(_ctx(_extras(), price=price)) is None


@pytest.mark.parametrize("atr", [None, 0.0, -1.0, 40.0])
def test_unusable_atr_or_stop_below_zero_no_signal(atr):  # noqa: ANN001
    # 40 * 3 = 120 > entry 100 -> stop <= 0 -> refused.
    assert InsiderCluster().evaluate(_ctx(_extras(), atr=atr)) is None


def test_reference_price_none_treated_as_zero():
    ctx = _ctx(_extras())
    ctx.reference_price = None
    assert InsiderCluster().evaluate(ctx) is None
