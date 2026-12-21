"""Characterization tests for news scoring and press-wire parsing.

Wire feeds are parsed from in-memory RSS strings (feedparser accepts a
string), so nothing touches the network.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from src.data.news.base import RawNews
from src.data.news.scorer import (
    DEFAULT_SOURCE_WEIGHT,
    FORM_WEIGHT,
    KEYWORDS,
    SOURCE_WEIGHT,
    NewsScore,
    score_news,
    score_raw,
)
from src.data.news.wires import WIRE_FEEDS, WireCollector, all_wire_collectors, extract_tickers

# --- scorer ----------------------------------------------------------


@pytest.mark.parametrize("headline", ["", "Company opens new office in Austin", "   "])
def test_unknown_or_empty_headline_scores_zero(headline):
    s = score_news(headline)
    assert (s.direction, s.importance, s.matched) == (0.0, 0.0, [])
    assert not s.is_actionable


def test_none_headline_and_body_do_not_crash():
    assert score_news(None, None).importance == 0.0  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "headline,label,sign",
    [
        ("Biotech receives FDA approval for lead drug", "fda_onayi", +1),
        ("ACME raises full-year guidance", "beklenti_yukseltme", +1),
        ("ACME to be acquired by BigCo", "satin_alma", +1),
        ("Trial met its primary endpoint", "faz3_basari", +1),
        ("ACME announces buyback", "geri_alim", +1),
        ("ACME files for Chapter 11", "iflas", -1),
        ("ACME cuts guidance", "beklenti_dusurme", -1),
        ("SEC investigation into ACME", "sorusturma", -1),
        ("ACME misses estimates", "beklenti_altinda", -1),
        ("ACME recalls 10,000 vehicles", "geri_cagirma", -1),
        ("CFO steps down", "ust_yonetim_ayrilik", -1),
        ("Analyst downgrades ACME", "not_dusurme", -1),
        ("Nasdaq notice of noncompliance", "kotasyon_riski", -1),
    ],
)
def test_headline_classification_and_direction(headline, label, sign):
    s = score_news(headline, source="edgar")
    assert label in s.matched
    assert s.direction * sign > 0


def test_case_insensitive_matching():
    assert "iflas" in score_news("ACME FILES FOR CHAPTER 11 BANKRUPTCY").matched


def test_trading_halt_is_neutral_direction_high_importance():
    s = score_news("Trading halted for news", source="edgar")
    assert s.direction == 0.0 and s.importance == pytest.approx(0.9)
    assert not s.is_actionable  # |direction| < 0.3


def test_body_match_is_half_weight_of_headline_match():
    head = score_news("FDA approval granted", source="edgar")
    body = score_news("Update", body="... FDA approval granted ...", source="edgar")
    assert body.importance == pytest.approx(head.importance * 0.5, abs=1e-3)
    assert body.rationale["headline_hits"] == 0 and head.rationale["headline_hits"] == 1


def test_body_only_scanned_to_2000_chars():
    body = "x" * 2000 + " bankruptcy"
    assert score_news("Update", body=body).importance == 0.0
    assert score_news("Update", body="x" * 1980 + " bankruptcy").importance > 0.0


def test_headline_match_not_double_counted_with_body():
    s = score_news("Chapter 11 filing", body="Chapter 11 chapter 11", source="edgar")
    assert s.matched == ["iflas"] and s.rationale["hit_count"] == 1


def test_importance_strongest_plus_15pct_of_next_two_capped_at_one():
    # fda (.95) + buyback (.50) + dividend (.40) + stock split (.35): only 2 extras count
    s = score_news("FDA approval, buyback, dividend increase and stock split", source="edgar")
    expected = min(1.0, 0.95 + 0.15 * 0.50 + 0.15 * 0.40)
    assert s.importance == pytest.approx(expected, abs=1e-3)
    assert len(s.matched) == 4


def test_mixed_signals_weighted_direction_between_extremes():
    s = score_news("ACME raises guidance but SEC investigation opens", source="edgar")
    assert -1.0 <= s.direction <= 1.0
    assert "beklenti_yukseltme" in s.matched and "sorusturma" in s.matched
    # sorusturma (-.80, imp .85) outweighs raise (+.75, imp .80)
    assert s.direction < 0


@pytest.mark.parametrize("source,weight", list(SOURCE_WEIGHT.items()))
def test_source_weight_scales_importance(source, weight):
    base = score_news("FDA approval", source="edgar").importance
    assert score_news("FDA approval", source=source).importance == pytest.approx(
        base * weight, abs=1e-3
    )


def test_source_lookup_is_case_insensitive_and_unknown_gets_default():
    assert score_news("FDA approval", source="EDGAR").rationale["source_weight"] == 1.0
    assert (
        score_news("FDA approval", source="randomblog").rationale["source_weight"]
        == DEFAULT_SOURCE_WEIGHT
    )
    assert score_news("FDA approval").rationale["source_weight"] == DEFAULT_SOURCE_WEIGHT


def test_aggregators_not_actionable_at_default_threshold():
    """Google/Yahoo are post-reaction (0.25 weight): even FDA approval stays < 0.5."""
    s = score_news("FDA approval", source="google_news")
    assert s.importance < 0.5 and not s.is_actionable


def test_form_type_only_boosts_never_lowers():
    plain = score_news("Chapter 11", source="finnhub")
    for form, w in FORM_WEIGHT.items():
        boosted = score_news("Chapter 11", source="finnhub", form_type=form)
        assert boosted.importance >= plain.importance
        assert boosted.rationale["form_weight"] == w
    assert (
        score_news("Chapter 11", source="finnhub", form_type="WEIRD").importance == plain.importance
    )


def test_importance_capped_at_one_and_direction_clamped():
    s = score_news("Chapter 11 bankruptcy going concern", source="edgar", form_type="8-K")
    assert s.importance <= 1.0 and -1.0 <= s.direction <= 1.0


def test_is_actionable_thresholds():
    assert NewsScore(0.3, 0.5).is_actionable
    assert not NewsScore(0.29, 0.9).is_actionable
    assert not NewsScore(0.9, 0.49).is_actionable
    assert NewsScore(-0.9, 0.9).is_actionable


def test_score_raw_delegates_fields():
    raw = RawNews("e:1", "edgar", datetime.now(UTC), "Chapter 11", body=None, form_type="8-K")
    assert score_raw(raw) == score_news("Chapter 11", None, "edgar", "8-K")


def test_scoring_is_deterministic_and_pure():
    a = score_news("ACME cuts guidance", "body", "businesswire", "8-K")
    assert a == score_news("ACME cuts guidance", "body", "businesswire", "8-K")


def test_all_keywords_compile_and_have_valid_ranges():
    for k in KEYWORDS:
        assert -1.0 <= k.direction <= 1.0 and 0.0 <= k.importance <= 1.0


def test_negation_is_not_understood():
    """CHARACTERIZATION (known limitation): rule engine has no negation handling,
    so 'no bankruptcy' / 'denies SEC investigation' score as strongly negative.
    Mitigation upstream: news_reaction needs price confirmation."""
    s = score_news("ACME says it has no plans for bankruptcy", source="edgar")
    assert "iflas" in s.matched and s.direction < -0.9 and s.is_actionable


@pytest.mark.xfail(
    strict=True,
    reason="BUG: 'going concern' keyword also fires on 'no going concern doubt'/'removes going "
    "concern language' (positive news) -> scored -0.95 bankruptcy. src/data/news/scorer.py:79",
)
def test_removal_of_going_concern_warning_is_not_bankruptcy():
    s = score_news("Auditor removes going concern language after refinancing", source="edgar")
    assert s.direction >= 0.0


# --- wires: ticker extraction ---------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("ACME Corp. (NASDAQ: ACME) announced", ["ACME"]),
        ("(NYSE:XOM) and (NASDAQ: AAPL)", ["AAPL", "XOM"]),
        ("(NYSE American: ABC)", ["ABC"]),
        ("(nasdaq: aapl)", ["AAPL"]),
        ("(NYSE: BRK.B)", ["BRK.B"]),
        ("(TSX: SHOP) (OTC: ABCDE)", ["ABCDE", "SHOP"]),
        ("(NASDAQ: AAPL) ... (NASDAQ: AAPL)", ["AAPL"]),
        ("no ticker here", []),
        ("", []),
        ("(Nasdaq Global Market: XYZ)", []),
        ("(LSE: VOD)", []),
        ("(NASDAQ: TOOLONGSYM)", []),
        ("NASDAQ: AAPL without parentheses", []),
    ],
)
def test_extract_tickers(text, expected):
    assert extract_tickers(text) == expected


def test_extract_tickers_none_safe():
    assert extract_tickers(None) == []  # type: ignore[arg-type]


# --- wires: collector ------------------------------------------------

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>t</title>
<item><title>ACME (NASDAQ: ACME) raises guidance</title><link>http://x/1</link>
 <guid>g1</guid><description>Body (NYSE: XOM)</description>
 <pubDate>Tue, 03 Mar 2026 16:00:00 +0000</pubDate></item>
<item><title>Offset zone item</title><link>http://x/2</link>
 <pubDate>Tue, 03 Mar 2026 11:00:00 -0500</pubDate></item>
<item><title>No date item</title><link>http://x/3</link></item>
<item><title></title><link>http://x/4</link><pubDate>Wed, 04 Mar 2026 10:00:00 GMT</pubDate></item>
</channel></rss>"""


def _fetch(xml, **kw):  # noqa: ANN001, ANN003
    c = WireCollector("businesswire", url=xml, rate_per_second=1000.0)
    return c.fetch(**kw)


def test_unknown_wire_name_without_url_rejected():
    with pytest.raises(ValueError):
        WireCollector("nonsense")
    assert WireCollector("nonsense", url="x").url == "x"


def test_all_wire_collectors_default_and_subset():
    assert [c.source_name for c in all_wire_collectors()] == list(WIRE_FEEDS)
    assert [c.source_name for c in all_wire_collectors(["prnewswire"])] == ["prnewswire"]
    assert WireCollector("globenewswire").url == WIRE_FEEDS["globenewswire"]


def test_fetch_parses_entries_and_skips_undated():
    items = _fetch(RSS)
    assert [i.headline for i in items] == [
        "ACME (NASDAQ: ACME) raises guidance",
        "Offset zone item",
        "",
    ]
    first = items[0]
    assert first.external_id == "businesswire:g1" and first.source == "businesswire"
    assert first.url == "http://x/1" and first.body == "Body (NYSE: XOM)"
    assert first.tickers == ["ACME", "XOM"]  # title + summary


def test_fetch_timestamps_are_utc_aware_and_offset_normalised():
    items = _fetch(RSS)
    assert all(i.published_at.tzinfo is not None for i in items)
    assert items[0].published_at == datetime(2026, 3, 3, 16, 0, tzinfo=UTC)
    # 11:00 -0500 == 16:00 UTC
    assert items[1].published_at == datetime(2026, 3, 3, 16, 0, tzinfo=UTC)
    assert items[2].published_at == datetime(2026, 3, 4, 10, 0, tzinfo=UTC)


def test_external_id_falls_back_to_link_when_no_guid():
    items = _fetch(RSS)
    assert items[1].external_id.startswith("businesswire:")
    assert "x/2" in items[1].external_id


def test_since_filter_is_inclusive_and_tz_converted():
    t = datetime(2026, 3, 3, 16, 0, tzinfo=UTC)
    assert len(_fetch(RSS, since=t)) == 3  # equal timestamps kept
    assert len(_fetch(RSS, since=t + timedelta(seconds=1))) == 1
    est = datetime(2026, 3, 3, 17, 0, tzinfo=UTC).astimezone(
        __import__("zoneinfo").ZoneInfo("America/New_York")
    )
    assert len(_fetch(RSS, since=est)) == 1


def test_since_naive_datetime_is_refused():
    with pytest.raises(ValueError):
        _fetch(RSS, since=datetime(2026, 3, 3, 16, 0))


def test_garbled_feed_returns_empty_not_exception():
    assert _fetch("<<<this is not xml") == []
    assert _fetch("<html><body>503 Service Unavailable</body></html>") == []


def test_feedparser_exception_returns_empty(monkeypatch):
    import feedparser

    def boom(url):  # noqa: ANN001
        raise OSError("dns")

    monkeypatch.setattr(feedparser, "parse", boom)
    assert WireCollector("businesswire", rate_per_second=1000.0).fetch() == []


def test_updated_parsed_used_when_published_missing():
    atom = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
    <title>t</title><entry><title>A</title><id>urn:1</id>
    <updated>2026-03-03T16:00:00Z</updated></entry></feed>"""
    (item,) = _fetch(atom)
    assert item.published_at == datetime(2026, 3, 3, 16, 0, tzinfo=UTC)
    assert item.external_id == "businesswire:urn:1"


def test_duplicate_entries_are_not_deduped_by_collector():
    """CHARACTERIZATION: dedupe is the consumer's job (stable external_id);
    the collector emits the same id twice if the feed does."""
    dup = RSS.replace(
        "<item><title>Offset",
        "<item><title>ACME (NASDAQ: ACME) raises guidance</title>"
        "<link>http://x/1</link><guid>g1</guid><pubDate>Tue, 03 Mar 2026 16:00:00 +0000</pubDate></item>"
        "<item><title>Offset",
        1,
    )
    ids = [i.external_id for i in _fetch(dup)]
    assert ids.count("businesswire:g1") == 2


def test_end_to_end_wire_headline_scores_with_wire_source_weight():
    xml = RSS.replace("raises guidance", "files for Chapter 11")
    s = score_raw(_fetch(xml)[0])
    assert s.rationale["source_weight"] == SOURCE_WEIGHT["businesswire"]
    assert s.direction < 0
