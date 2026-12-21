"""src/learn/ingest.py + extract.py — legal guard and rule-based parsing."""

from __future__ import annotations

import pytest

from src.learn.extract import (
    HypothesisSpec,
    extract_all,
    extract_claimed_success,
    extract_from_document,
    extract_timeframe,
    find_setups,
)
from src.learn.ingest import (
    ForbiddenSourceError,
    SourceIngester,
    SourceType,
    assert_source_allowed,
)

# --- ingest -----------------------------------------------------------------


@pytest.mark.parametrize("stype", [s.value for s in SourceType])
def test_every_allowed_type_passes(stype):
    assert assert_source_allowed(stype).value == stype


@pytest.mark.parametrize(
    "stype",
    ["youtube_scrape", "paid_course", "pirated", "yt_dlp", "youtube-dl", "PAID_COURSE", "tiktok"],
)
def test_forbidden_or_unknown_types_raise(stype):
    with pytest.raises(ForbiddenSourceError):
        assert_source_allowed(stype)


@pytest.mark.parametrize(
    "url", ["https://x.com/yt_dlp/video", "https://site/paid_course/1", "http://a/YOUTUBE-DL"]
)
def test_forbidden_pattern_in_url_blocks_otherwise_allowed_type(url):
    with pytest.raises(ForbiddenSourceError, match="yasakli"):
        assert_source_allowed("public_blog", url)


def test_unknown_type_message_lists_allowed():
    with pytest.raises(ForbiddenSourceError, match="izin verilmeyen"):
        assert_source_allowed("podcast")


def test_add_and_stats_and_documents_is_copy():
    ing = SourceIngester()
    d = ing.add("a", "public_blog", "T", "one two three", url="https://b.example/x", k=1)
    ing.add("b", "public_blog", "T2", "x")
    ing.add("c", "academic_paper", "T3", "y")
    assert d.word_count == 3 and d.metadata == {"k": 1}
    assert ing.stats() == {"public_blog": 2, "academic_paper": 1}
    ing.documents.clear()  # mutating the returned list must not affect the pool
    assert len(ing.documents) == 3


def test_forbidden_add_does_not_store():
    ing = SourceIngester()
    with pytest.raises(ForbiddenSourceError):
        ing.add("a", "paid_course", "T", "c")
    assert ing.documents == []


def test_add_local_file(tmp_path):
    p = tmp_path / "book.txt"
    p.write_bytes("Buy the breakout.\xff".encode("latin-1"))  # invalid utf-8 -> replaced
    ing = SourceIngester()
    doc = ing.add_local_file(p, "owned_book")
    assert doc.source_id == "file:book.txt" and doc.title == "book"
    assert doc.source_type is SourceType.OWNED_BOOK
    assert "Buy the breakout." in doc.content


def test_add_local_file_missing_and_forbidden(tmp_path):
    ing = SourceIngester()
    with pytest.raises(FileNotFoundError):
        ing.add_local_file(tmp_path / "nope.txt", "owned_book")
    p = tmp_path / "c.txt"
    p.write_text("x")
    with pytest.raises(ForbiddenSourceError):
        ing.add_local_file(p, "paid_course")


class _Resp:
    def __init__(self, status=200, text=""):
        self.status_code, self.text = status, text


class _Session:
    def __init__(self, resp=None, exc=None):
        self.resp, self.exc, self.calls = resp, exc, []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params, timeout))
        if self.exc:
            raise self.exc
        return self.resp


ATOM = (
    '<feed xmlns="http://www.w3.org/2005/Atom"><entry><title> A Title </title>'
    "<summary> Buy when X. </summary></entry></feed>"
)


def test_add_arxiv_parses_atom_with_injected_session():
    sess = _Session(_Resp(200, ATOM))
    ing = SourceIngester()
    doc = ing.add_arxiv("q-fin/1234", session=sess)
    assert doc.title == "A Title" and doc.content == "Buy when X."
    assert doc.source_type is SourceType.ACADEMIC_PAPER
    assert doc.url == "https://arxiv.org/abs/q-fin/1234"
    assert sess.calls[0][1]["id_list"] == "q-fin/1234"


def test_add_arxiv_failure_modes_return_none():
    ing = SourceIngester()
    assert ing.add_arxiv("1", session=_Session(_Resp(503))) is None
    empty = '<feed xmlns="http://www.w3.org/2005/Atom"></feed>'
    assert ing.add_arxiv("1", session=_Session(_Resp(200, empty))) is None
    assert ing.add_arxiv("1", session=_Session(_Resp(200, "<not xml"))) is None
    assert ing.add_arxiv("1", session=_Session(exc=ConnectionError("no net"))) is None
    assert ing.documents == []


# --- extract: small helpers -------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("works 70% of the time", 0.70),
        ("Win rate of 65% here", 0.65),
        ("accuracy: 60 %", 0.60),
        ("It works 85% in trends", 0.85),
        ("success rate 55%", 0.55),
        ("no number here", None),
        ("0% of the time", None),  # out of 1..100
        ("150% of the time", None),
    ],
)
def test_extract_claimed_success(text, expected):
    assert extract_claimed_success(text) == expected


@pytest.mark.parametrize(
    "text,expected",
    [
        ("on the 15 minute chart", "15m"),
        ("a 5-min scalp", "5m"),
        ("the 4 hour chart", "4h"),
        ("daily chart", "1d"),
        ("Haftalik grafik", "1w"),
        ("nothing", "1d"),
    ],
)
def test_extract_timeframe(text, expected):
    assert extract_timeframe(text) == expected


def test_extract_timeframe_custom_default():
    assert extract_timeframe("nothing", default="1h") == "1h"


def test_find_setups_case_insensitive():
    assert ("bull flag", "boga bayragi") in find_setups("A BULL FLAG and a Golden Cross")
    assert find_setups("random text") == []


# --- extract_from_document --------------------------------------------------


def _doc(content, stype="public_blog", url=None):
    return SourceIngester().add("src:1", stype, "My Title", content, url=url)


def test_extracts_full_spec():
    doc = _doc(
        "The bull flag is reliable. Buy the breakout of the consolidation high. "
        "Target is 2x ATR, stop below the low. This works 70% of the time on the 15 minute chart."
    )
    specs = extract_from_document(doc)
    names = [s.isim for s in specs]
    assert "boga bayragi" in names and "kirilim" in names
    # window is +-2 sentences: the claim sentence is 3 away from the flag -> not seen
    flag = next(s for s in specs if s.isim == "boga bayragi")
    assert flag.zaman_dilimi == "1d" and flag.iddia_edilen_basari is None
    s = next(s for s in specs if s.isim == "kirilim")
    assert s.zaman_dilimi == "15m"
    assert s.iddia_edilen_basari == 0.70
    assert s.guven == 0.6  # has an exit sentence
    assert s.kaynak == "src:1" and s.kaynak_turu == "public_blog"
    assert s.metadata["document_title"] == "My Title"
    assert s.is_testable
    assert s.as_dict()["isim"] == "kirilim"


def test_source_prefers_url_over_id():
    doc = _doc("Buy the breakout today.", url="https://b.example/p")
    assert extract_from_document(doc)[0].kaynak == "https://b.example/p"


def test_no_entry_marker_means_no_spec():
    # setup named but nothing says how to enter -> never invented
    assert extract_from_document(_doc("A head and shoulders is a pattern. It looks nice.")) == []


def test_missing_exit_gets_default_text_and_lower_confidence():
    specs = extract_from_document(_doc("Buy the pullback."))
    s = specs[0]
    assert s.guven == 0.4 and s.cikis.startswith("belirtilmemis")


def test_empty_or_setupless_content():
    assert extract_from_document(_doc("")) == []
    assert extract_from_document(_doc("   \n  ")) == []
    assert extract_from_document(_doc("Buy low and sell high.")) == []


def test_same_setup_twice_in_doc_emits_once():
    specs = extract_from_document(
        _doc("Buy the breakout. Another breakout. Enter on the breakout.")
    )
    assert [s.isim for s in specs].count("kirilim") == 1


def test_long_text_is_truncated():
    spec = extract_from_document(_doc("Buy the breakout " + "x " * 1000 + "."))[0]
    assert len(spec.giris) <= 600 and len(spec.ham_metin) <= 1000


def test_extract_all_concatenates_and_is_deterministic():
    docs = [_doc("Buy the breakout."), _doc("Enter the pullback.")]
    a = extract_all(docs)
    b = extract_all(docs)
    assert [s.as_dict() for s in a] == [s.as_dict() for s in b]
    assert len(a) == 2


def test_untestable_spec_property():
    s = HypothesisSpec("n", "  ", "x", "1d", "k", "t")
    assert not s.is_testable
    assert not HypothesisSpec("", "enter", "x", "1d", "k", "t").is_testable
