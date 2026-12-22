"""Characterization: src/data/insider.py bosluklari + src/data/stream*.py bosluklari."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from src.core.types import Quote
from src.data.insider import (
    InsiderBook,
    InsiderTransaction,
    is_plausible,
    parse_form4,
    validate_against_market,
)
from src.data.stream import MarketStream, QuoteCache, StreamState, parse_quote
from src.data.stream_client import CapitalStreamClient
from tests.conftest import MID_SESSION

# --------------------------------------------------------------------------
# insider.py
# --------------------------------------------------------------------------


def _txn(
    name="A",
    filed=date(2024, 5, 1),
    code="P",
    shares=1000.0,
    price=50.0,
    after=5000.0,
    title="Director",
    ticker="TEST",
) -> InsiderTransaction:
    return InsiderTransaction(
        ticker=ticker,
        cik="1",
        insider_name=name,
        is_director=True,
        is_officer=False,
        is_ten_percent_owner=False,
        officer_title=title,
        transaction_code=code,
        transaction_date=filed,
        filed_date=filed,
        shares=shares,
        price_per_share=price,
        shares_owned_after=after,
    )


def _xml(txns: str, extra_owner: str = "") -> str:
    return f"""<ownershipDocument>
  <issuer><issuerCik>0000001</issuerCik><issuerTradingSymbol>abc</issuerTradingSymbol></issuer>
  <reportingOwner>
    <reportingOwnerId><rptOwnerName>Kisi</rptOwnerName></reportingOwnerId>
    <reportingOwnerRelationship>{extra_owner}</reportingOwnerRelationship>
  </reportingOwner>
  <nonDerivativeTable>{txns}</nonDerivativeTable>
</ownershipDocument>"""


def _t(code="P", date_="2024-05-10", shares="100", price="10", after="500") -> str:
    return f"""<nonDerivativeTransaction>
      <transactionDate><value>{date_}</value></transactionDate>
      <transactionCoding><transactionCode>{code}</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>{shares}</value></transactionShares>
        <transactionPricePerShare><value>{price}</value></transactionPricePerShare>
      </transactionAmounts>
      <postTransactionAmounts>
        <sharesOwnedFollowingTransaction><value>{after}</value></sharesOwnedFollowingTransaction>
      </postTransactionAmounts>
    </nonDerivativeTransaction>"""


class TestParseRobustness:
    def test_malformed_xml_returns_empty_not_raise(self):
        assert parse_form4("<not xml", "T", date(2024, 1, 1)) == []
        assert parse_form4("", "T", date(2024, 1, 1)) == []

    def test_symbol_uppercased_and_falls_back_to_ticker_arg(self):
        out = parse_form4(_xml(_t()), "ZZZ", date(2024, 5, 12))
        assert out[0].ticker == "ABC"
        no_sym = _xml(_t()).replace("<issuerTradingSymbol>abc</issuerTradingSymbol>", "")
        assert parse_form4(no_sym, "zzz", date(2024, 5, 12))[0].ticker == "ZZZ"

    def test_filed_date_is_the_argument_not_transaction_date(self):
        t = parse_form4(_xml(_t(date_="2024-05-10")), "T", date(2024, 5, 14))[0]
        assert t.filed_date == date(2024, 5, 14) and t.transaction_date == date(2024, 5, 10)

    @pytest.mark.parametrize(
        "txn",
        [
            _t(shares="0"),  # sifir hisse
            _t(shares="-5"),  # negatif
            _t(shares="abc"),  # sayi degil -> 0.0 -> atla
            _t(shares=""),  # bos
            _t(date_="not-a-date"),  # bozuk tarih
            _t(date_=""),  # tarih yok
            _t(code=""),  # kod yok
        ],
    )
    def test_unusable_transactions_are_skipped(self, txn):
        assert parse_form4(_xml(txn), "T", date(2024, 5, 12)) == []

    def test_datetime_suffix_in_date_is_truncated(self):
        t = parse_form4(_xml(_t(date_="2024-05-10T00:00:00")), "T", date(2024, 5, 12))
        assert t[0].transaction_date == date(2024, 5, 10)

    def test_bad_price_becomes_zero_and_is_flagged_implausible_downstream(self):
        t = parse_form4(_xml(_t(price="n/a")), "T", date(2024, 5, 12))[0]
        assert t.price_per_share == 0.0 and t.value_usd == 0.0
        assert not is_plausible({"price": t.price_per_share, "shares": t.shares, "value_usd": 0.0})

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("1", True),
            ("true", True),
            ("TRUE", True),
            ("0", False),
            ("false", False),
            ("yes", False),
        ],
    )
    def test_relationship_flags(self, raw, expected):
        xml = _xml(_t(), f"<isDirector>{raw}</isDirector>")
        assert parse_form4(xml, "T", date(2024, 5, 12))[0].is_director is expected

    def test_missing_reporting_owner_still_parses_transactions(self):
        xml = _xml(_t()).replace("<reportingOwner>", "<x>").replace("</reportingOwner>", "</x>")
        t = parse_form4(xml, "T", date(2024, 5, 12))
        assert len(t) == 1 and t[0].insider_name == "" and not t[0].is_director

    def test_no_post_transaction_block_gives_zero_owned_after(self):
        txn = _t().split("<postTransactionAmounts>")[0] + "</nonDerivativeTransaction>"
        t = parse_form4(_xml(txn), "T", date(2024, 5, 12))[0]
        assert t.shares_owned_after == 0.0


class TestTransactionProperties:
    def test_ownership_increase_from_zero_is_full_conviction(self):
        assert _txn(shares=1000, after=1000).ownership_increase_pct == 1.0
        assert _txn(shares=1000, after=500).ownership_increase_pct == 1.0  # tutarsiz veri -> 1.0
        assert _txn(shares=1000, after=0).ownership_increase_pct == 1.0

    def test_ownership_increase_ratio(self):
        assert _txn(shares=100, after=1100).ownership_increase_pct == pytest.approx(0.1)

    @pytest.mark.parametrize(
        ("title", "senior"),
        [
            ("Chief Executive Officer", True),
            ("CEO", True),
            ("ceo & founder", True),
            ("Chief Financial Officer", True),
            ("CFO", True),
            ("President", True),
            ("VP Sales", False),
            ("Director", False),
            ("", False),
            ("Vice President", True),
        ],  # 'president' alt dizesi: karakterize edilen davranis
    )
    def test_is_senior_title_matching(self, title, senior):
        assert _txn(title=title).is_senior is senior

    @pytest.mark.parametrize("code", ["A", "M", "F", "G", "C", "E", "H", "I", "L", "U", "W", "Z"])
    def test_mechanical_codes_are_not_buys(self, code):
        t = _txn(code=code)
        assert t.is_mechanical and not t.is_open_market_buy

    def test_p_and_s_are_neither_mechanical(self):
        assert not _txn(code="P").is_mechanical and not _txn(code="S").is_mechanical


class TestClusterBoundaries:
    when = date(2024, 6, 1)

    def test_window_edges_inclusive_both_sides(self):
        start = self.when - timedelta(days=90)
        book = InsiderBook([_txn("A", start), _txn("B", self.when)])
        assert book.cluster_score("TEST", self.when)["n_buyers"] == 2
        outside = InsiderBook([_txn("A", start - timedelta(days=1))])
        assert outside.cluster_score("TEST", self.when) is None

    def test_filings_after_decision_date_are_excluded_no_lookahead(self):
        future = InsiderBook([_txn("A", self.when + timedelta(days=1))])
        assert future.cluster_score("TEST", self.when) is None

    def test_value_threshold_inclusive(self):
        at = InsiderBook([_txn(shares=500, price=50.0)])  # tam 25_000
        assert at.cluster_score("TEST", self.when) is not None
        below = InsiderBook([_txn(shares=499, price=50.0)])
        assert below.cluster_score("TEST", self.when) is None

    def test_other_ticker_and_sells_excluded(self):
        book = InsiderBook([_txn(ticker="OTHER"), _txn(code="S")])
        assert book.cluster_score("TEST", self.when) is None

    def test_score_is_buyers_plus_one_for_senior(self):
        r = InsiderBook([_txn("A"), _txn("B", title="CEO")]).cluster_score("TEST", self.when)
        assert r["score"] == 3.0 and r["has_senior"] and r["n_buyers"] == 2
        plain = InsiderBook([_txn("A"), _txn("B")]).cluster_score("TEST", self.when)
        assert plain["score"] == 2.0 and not plain["has_senior"]

    def test_aggregates(self):
        r = InsiderBook(
            [_txn("A", shares=1000, after=1000), _txn("B", shares=1000, after=11000)]
        ).cluster_score("TEST", self.when)
        assert r["total_value_usd"] == pytest.approx(2000 * 50.0)
        assert r["mean_ownership_increase"] == pytest.approx((1.0 + 0.1) / 2)
        assert r["n_transactions"] == 2 and r["as_of"] == self.when and r["ticker"] == "TEST"

    def test_ticker_match_is_case_sensitive(self):
        assert InsiderBook([_txn()]).cluster_score("test", self.when) is None

    def test_stats_counts_codes_buys_sells_mechanical(self):
        book = InsiderBook(
            [
                _txn(code="P"),
                _txn(code="P", ticker="B"),
                _txn(code="S"),
                _txn(code="M"),
                _txn(code="M"),
                _txn(code="M"),
                _txn(code="A"),
            ]
        )
        s = book.stats()
        assert s["total"] == 7 and s["open_market_buys"] == 2 and s["open_market_sells"] == 1
        assert s["mechanical"] == 4 and s["tickers"] == 2
        assert list(s["by_code"].items())[0] == ("M", 3)  # azalan sira
        assert InsiderBook([]).stats()["total"] == 0


class TestPlausibilityBoundaries:
    @pytest.mark.parametrize(
        ("price", "shares", "ok"),
        [
            (0.01, 1e6, True),  # MIN fiyat dahil
            (0.0099, 1e6, False),
            (1_000_000.0, 100, True),  # MAX fiyat dahil
            (1_000_000.01, 100, False),
            (1_000.0, 500_000, True),  # value == MAX_PLAUSIBLE_VALUE dahil
            (1_000.0, 500_001, False),
            (float("nan"), 100, False),
            (10.0, float("nan"), False),
        ],
    )
    def test_bounds(self, price, shares, ok):
        row = {"price": price, "shares": shares, "value_usd": price * shares}
        assert is_plausible(row) is ok

    def test_missing_keys_default_to_implausible(self):
        assert is_plausible({}) is False


class TestValidateAgainstMarketEdges:
    row = {
        "ticker": "A",
        "trans_date": "2024-05-10",
        "price": 75.0,
        "shares": 100,
        "value_usd": 7500,
    }

    def test_deviation_exactly_at_limit_is_kept(self):
        clean, stats = validate_against_market([self.row], lambda t, d: 50.0)  # |75/50-1| = 0.5
        assert len(clean) == 1 and stats["price_mismatch"] == 0

    def test_deviation_just_over_limit_is_dropped(self):
        clean, stats = validate_against_market([{**self.row, "price": 75.1}], lambda t, d: 50.0)
        assert clean == [] and stats["price_mismatch"] == 1

    def test_bad_or_missing_trans_date_counts_as_implausible(self):
        rows = [
            {**self.row, "trans_date": "garbage"},
            {k: v for k, v in self.row.items() if k != "trans_date"},
        ]
        clean, stats = validate_against_market(rows, lambda t, d: 50.0)
        assert clean == [] and stats["implausible"] == 2

    @pytest.mark.parametrize("market", [None, 0.0, -1.0])
    def test_non_positive_market_price_is_unverified_but_kept(self, market):
        clean, stats = validate_against_market([self.row], lambda t, d: market)
        assert len(clean) == 1 and stats["unverified"] == 1

    def test_lookup_receives_ticker_and_parsed_date_and_stats_totals(self):
        seen = []
        rows = [self.row, {**self.row, "price": 0.0}]
        clean, stats = validate_against_market(rows, lambda t, d: seen.append((t, d)) or 75.0)
        assert seen == [("A", date(2024, 5, 10))]
        assert stats == {
            "total": 2,
            "implausible": 1,
            "price_mismatch": 0,
            "unverified": 0,
            "clean": 1,
        }


# --------------------------------------------------------------------------
# stream.py / stream_client.py bosluklari
# --------------------------------------------------------------------------


def test_uptime_zero_until_connected_then_positive():
    s = StreamState()
    assert s.uptime_seconds == 0.0
    ms = MarketStream()
    assert ms.status()["uptime_seconds"] == 0.0
    ms.on_connected()
    assert ms.state.connected and ms.state.uptime_seconds >= 0.0


def test_quote_cache_unknown_ticker_is_none_everywhere():
    c = QuoteCache()
    assert c.get("X") is None and c.get_fresh("X") is None and c.age_seconds("X") is None
    assert c.stale_tickers() == [] and len(c) == 0


def test_freshness_boundary_is_inclusive_at_max_staleness():
    c = QuoteCache(max_staleness_seconds=5.0)
    c.put(Quote(ticker="A", bid=1.0, ask=1.1, ts=MID_SESSION))
    assert c.get_fresh("A", MID_SESSION + timedelta(seconds=5)) is not None
    assert c.get_fresh("A", MID_SESSION + timedelta(seconds=5.001)) is None
    assert c.stale_tickers(MID_SESSION + timedelta(seconds=5)) == []
    assert c.stale_tickers(MID_SESSION + timedelta(seconds=5.001)) == ["A"]


def test_unusable_timestamp_falls_back_to_arrival_time():
    q = parse_quote({"epic": "A", "bid": 1, "ofr": 2, "timestamp": 1e18})  # ValueError dali
    assert q is not None and abs((q.ts - MID_SESSION).total_seconds()) > 0  # simdiki zaman
    nan = parse_quote({"epic": "A", "bid": 1, "ofr": 2, "timestamp": float("nan")})
    assert nan is not None


def test_on_closed_is_not_a_disconnect_and_callback_error_is_swallowed():
    def boom(reason):  # noqa: ANN001, ANN202
        raise RuntimeError("boom")

    ms = MarketStream(on_disconnect=boom)
    ms.on_connected()
    ms.on_closed()
    assert not ms.state.connected and ms.state.reconnects == 0
    ms.on_disconnected("net")  # geri cagrim patlar ama sizmaz
    assert ms.state.reconnects == 1 and ms.state.last_error == "net"


@pytest.mark.xfail(
    strict=True,
    reason="BUG: stream.py:136 `except (ValueError, OSError)` omits OverflowError; a quote with "
    "an absurd numeric timestamp (>= ~1e22) makes parse_quote/handle_message raise, which tears "
    "down the whole WS session (stream_client._run reconnect loop) instead of skipping one message.",
)
def test_absurd_timestamp_must_not_raise_from_handle_message():
    ms = MarketStream()
    ms.handle_message(
        {"destination": "quote", "payload": {"epic": "A", "bid": 1, "ofr": 2, "timestamp": 1e30}}
    )


def test_client_start_is_idempotent_and_stop_without_thread_is_safe():
    def connect(url):  # noqa: ANN001, ANN202
        raise ConnectionError("ag yok")  # oturum hic kurulmaz; thread yine de temiz durmali

    client = CapitalStreamClient(MarketStream(), lambda: None, "wss://x", connect_fn=connect)
    client.stop()  # thread yok: sorunsuz
    assert not client.is_running
    client.start()
    first = client._thread
    client.start()  # zaten calisiyor -> ayni thread
    assert client._thread is first
    client.stop(timeout=3.0)
    assert not client.is_running
    assert client.stream.state.reconnects >= 1  # session yok -> kopma sayildi
