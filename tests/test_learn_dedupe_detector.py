"""src/learn/dedupe.py + detector_gen.py."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from src.features.indicators import decision_frame
from src.learn.dedupe import (
    CanonicalHypothesis,
    dedupe_summary,
    deduplicate,
    normalise_name,
    token_similarity,
)
from src.learn.detector_gen import (
    ALLOWED_FEATURES,
    CONDITION_LIBRARY,
    KEYWORD_TO_CONDITIONS,
    Condition,
    Detector,
    DetectorGenerationError,
    generate_all,
    generate_detector,
)
from src.learn.extract import HypothesisSpec, extract_all
from src.learn.ingest import SourceIngester


def spec(isim, giris="enter long", cikis="exit", kt="public_blog", claim=None, guven=0.6, tf="1d"):
    return HypothesisSpec(
        isim=isim,
        giris=giris,
        cikis=cikis,
        zaman_dilimi=tf,
        kaynak="s",
        kaynak_turu=kt,
        iddia_edilen_basari=claim,
        guven=guven,
    )


# --- dedupe -----------------------------------------------------------------


@pytest.mark.parametrize(
    "name,key",
    [
        ("Bull Pennant", "boga bayragi"),
        ("  ALTIN  kesisim!! ", "hareketli ortalama kesisimi"),
        ("breakout", "kirilim"),
        ("Donchian Kirilimi", "kirilim"),
        ("orb", "acilis araligi"),
        ("my pullback entry", "geri cekilme"),  # substring alias hit
        ("breakouts", "kirilim"),
        ("pullbacks", "geri cekilme"),
        ("kırılım", "kirilim"),
        ("Altın Kesişim", "hareketli ortalama kesisimi"),
        ("Boğa Bayrağı", "boga bayragi"),
        ("momentumlu", "momentum"),
        ("breakoutlar", "kirilim"),
        ("İLK ORB", "acilis araligi"),
    ],
)
def test_normalise_name_synonyms(name, key):
    assert normalise_name(name) == key


def test_normalise_name_unknown_sorts_tokens_and_drops_stopwords():
    assert normalise_name("the Zed and Alpha") == "alpha zed"
    assert normalise_name("Alpha Zed") == normalise_name("zed, alpha")


def test_normalise_name_empty_and_none():
    assert normalise_name("") == ""
    assert normalise_name(None) == ""  # type: ignore[arg-type]
    assert normalise_name("the and") == "the and"  # all stopwords: falls back to cleaned


def test_normalise_name_alias_needs_word_boundary():
    assert normalise_name("forbes") != "acilis araligi"


@pytest.mark.parametrize("name", ["forbes", "absorb", "sorbet", "orbit"])
def test_normalise_name_orb_negatives(name):
    assert normalise_name(name) == name


def test_normalise_name_first_occurrence_wins_across_groups():
    assert normalise_name("breakout pullback") == "kirilim"
    assert normalise_name("pullback after breakout") == "geri cekilme"


def test_normalise_name_longest_wins_at_same_position():
    # "opening range breakout" must not collapse to the shorter "breakout"
    assert normalise_name("opening range breakout") == "acilis araligi"


def test_token_similarity_jaccard():
    assert token_similarity("x y z", "x y z") == 1.0
    assert token_similarity("x y", "y z") == pytest.approx(1 / 3)
    assert token_similarity("the a", "x") == 0.0  # stopwords only
    assert token_similarity("", "x") == 0.0
    assert token_similarity(None, None) == 0.0  # type: ignore[arg-type]
    assert token_similarity("Buy, Now!", "buy now") == 1.0


def test_dedupe_merges_synonyms_and_keeps_distinct():
    specs = [
        spec("breakout", "alpha beta"),
        spec("donchian kirilimi", "gamma delta"),
        spec("pullback", "epsilon zeta"),
    ]
    out = deduplicate(specs)
    keys = {c.canonical_key: c.occurrence_count for c in out}
    assert keys == {"kirilim": 2, "geri cekilme": 1}


def test_dedupe_similarity_threshold_boundary():
    a = spec("alpha one", "w x y z")
    b_hi = spec("beta two", "w x y q")  # jaccard 3/5 = 0.6 -> merged (>=)
    assert len(deduplicate([a, b_hi])) == 1
    b_lo = spec("beta two", "w x q r")  # 2/6
    assert len(deduplicate([a, b_lo])) == 2
    assert len(deduplicate([a, b_hi], similarity_threshold=0.61)) == 2


def test_dedupe_empty():
    assert deduplicate([]) == []


def test_dedupe_is_deterministic_and_order_ranked():
    specs = [
        spec("alpha one", "p q", kt="public_blog"),
        spec("breakout", "r s", kt="academic_paper"),
        spec("beta two", "t u", kt="public_blog"),
        spec("pullback", "v w", kt="public_blog"),
        spec("pullback", "x y", kt="public_blog"),
    ]
    first = [(c.canonical_key, c.occurrence_count) for c in deduplicate(specs)]
    for _ in range(5):
        assert [(c.canonical_key, c.occurrence_count) for c in deduplicate(list(specs))] == first
    # academic first, then by occurrence_count
    assert first[0][0] == "kirilim"
    assert first[1] == ("geri cekilme", 2)


def test_dedupe_does_not_mutate_inputs():
    specs = [spec("breakout", "a b"), spec("breakout", "c d")]
    snapshot = [s.as_dict() for s in specs]
    deduplicate(specs)
    assert [s.as_dict() for s in specs] == snapshot


def test_canonical_properties_and_primary():
    c = CanonicalHypothesis(
        "k",
        "k",
        [
            spec("a", "short", claim=0.55, guven=0.4, kt="public_blog"),
            spec("a", "a much longer entry text", claim=0.9, guven=0.6, kt="academic_paper"),
            spec("a", "mid", claim=None, guven=0.6),
        ],
    )
    assert c.occurrence_count == 3
    assert c.source_types == {"public_blog", "academic_paper"}
    assert c.has_academic_source
    assert c.claimed_success_range == (0.55, 0.9)
    assert c.primary.giris == "a much longer entry text"  # max (guven, text length)
    d = c.as_dict()
    assert d["varyant_sayisi"] == 3 and d["iddia_edilen_basari_araligi"] == [0.55, 0.9]
    assert d["kaynak_turleri"] == ["academic_paper", "public_blog"]


def test_claimed_range_none_without_claims():
    c = CanonicalHypothesis("k", "k", [spec("a")])
    assert c.claimed_success_range is None
    assert c.as_dict()["iddia_edilen_basari_araligi"] is None


def test_dedupe_summary_formats():
    wide = CanonicalHypothesis("w", "wide", [spec("w", claim=0.55), spec("w", claim=0.90)])
    narrow = CanonicalHypothesis("n", "narrow", [spec("n", claim=0.60, kt="academic_paper")])
    text = dedupe_summary([wide, narrow], 3)
    assert "3 ham iddia -> 2 kanonik" in text
    assert "genis aralik" in text and "iddia %60" in text and "[akademik kaynak]" in text


def test_dedupe_summary_truncates_after_15():
    many = [CanonicalHypothesis(str(i), f"h{i}", [spec(f"h{i}")]) for i in range(18)]
    assert "ve 3 hipotez daha" in dedupe_summary(many, 18)


def test_distinct_setups_from_same_window_stay_distinct():
    ing = SourceIngester()
    ing.add("b", "public_blog", "t", "The bull flag is reliable. You buy the breakout of the high.")
    clusters = deduplicate(extract_all(ing.documents))
    assert len(clusters) == 2


# --- detector_gen -----------------------------------------------------------


def hyp(isim, giris="", cikis="", tf="1d"):
    s = spec(isim, giris, cikis, tf=tf)
    return CanonicalHypothesis(normalise_name(isim), isim, [s])


def test_all_library_features_are_whitelisted_and_names_consistent():
    for name, cond in CONDITION_LIBRARY.items():
        assert cond.name == name
        assert cond.required_features <= ALLOWED_FEATURES, name
    for _, names in KEYWORD_TO_CONDITIONS:
        assert set(names) <= set(CONDITION_LIBRARY)


def test_generate_bull_flag():
    d = generate_detector(hyp("boga bayragi", "buy breakout", "target"))
    names = [c.name for c in d.conditions]
    assert names[:3] == ["momentum_strong", "volume_dry_up", "trend_up"]
    assert d.direction == "long" and d.timeframe == "1d"
    assert d.source_spec["isim"] == "boga bayragi"
    assert d.required_features >= {"ret_20", "rel_volume", "ema_21", "ema_50"}
    assert "VE" in d.describe()


def test_generate_short_direction():
    assert generate_detector(hyp("ayi bayragi", "sell short")).direction == "short"
    assert generate_detector(hyp("olum kesisimi", "short on cross trend")).direction == "short"


def test_generate_rejects_inexpressible_hypothesis():
    with pytest.raises(DetectorGenerationError, match="URETILMEDI"):
        generate_detector(hyp("mystery pattern", "enter when vibes align"))
    # one condition < min_conditions=2
    with pytest.raises(DetectorGenerationError):
        generate_detector(hyp("x", "enter", "oversold"))
    assert len(generate_detector(hyp("x", "enter", "oversold"), min_conditions=1).conditions) == 1


def test_generate_conflicting_conditions_are_resolved():
    d = generate_detector(hyp("pullback", "enter bear flag trend", ""))
    names = {c.name for c in d.conditions}
    assert not ({"trend_up", "trend_down"} <= names)
    d2 = generate_detector(hyp("mean reversion", "oversold squeeze overbought strong trend"))
    n2 = {c.name for c in d2.conditions}
    assert not ({"oversold", "overbought"} <= n2)
    assert not ({"strong_trend", "weak_trend"} <= n2)


def test_generate_all_splits_ok_and_failed():
    ok = hyp("breakout", "buy the breakout with volume")
    bad = hyp("zzz", "enter")
    dets, failed = generate_all([ok, bad])
    assert [d.name for d in dets] == ["breakout"]
    assert failed[0][0] is bad and "sinirli DSL" in failed[0][1]


def test_generation_is_deterministic():
    h = hyp("momentum", "buy strong trend with volume")
    a = generate_detector(h)
    b = generate_detector(h)
    assert [c.name for c in a.conditions] == [c.name for c in b.conditions]


# --- Condition / Detector evaluation ---------------------------------------


def row(**kw):
    return pd.Series(kw, dtype=float)


def test_condition_boundaries():
    c = CONDITION_LIBRARY["oversold"]
    assert c.evaluate(row(rsi_14=29.99))
    assert not c.evaluate(row(rsi_14=30.0))  # strict <
    v = CONDITION_LIBRARY["volume_surge"]
    assert v.evaluate(row(rel_volume=2.0)) and not v.evaluate(row(rel_volume=1.99))
    assert CONDITION_LIBRARY["strong_trend"].evaluate(row(adx=25.01))
    assert not CONDITION_LIBRARY["strong_trend"].evaluate(row(adx=25.0))


def test_condition_nan_missing_and_broken_predicate_never_signal():
    c = CONDITION_LIBRARY["oversold"]
    assert not c.evaluate(row(rsi_14=float("nan")))
    assert not c.evaluate(row(adx=10.0))  # feature missing
    broken = Condition("b", "b", lambda r: 1 / 0, set())
    assert not broken.evaluate(row(x=1.0))


def test_detector_and_semantics_and_empty_scan():
    d = Detector("n", "k", [CONDITION_LIBRARY["oversold"], CONDITION_LIBRARY["weak_trend"]])
    assert d.matches(row(rsi_14=20, adx=10))
    assert not d.matches(row(rsi_14=20, adx=30))
    assert d.scan(pd.DataFrame()).empty


def ohlcv(n=320, seed=0):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    open_ = np.r_[close[0], close[:-1]] * (1 + rng.normal(0, 0.002, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.003, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.003, n)))
    vol = rng.integers(1_000, 5_000, n).astype(float)
    idx = pd.date_range("2020-01-01", periods=n, freq="D")
    return pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": vol}, index=idx
    )


@pytest.mark.parametrize("key", ["breakout_up", "oversold", "momentum_strong", "above_vwap"])
def test_detector_has_no_lookahead(key):
    """Mutating bar t (and everything after) must not change any signal at <= t."""
    det = Detector("n", "k", [CONDITION_LIBRARY[key]])
    base = ohlcv()
    full = det.scan(decision_frame(base))
    t = 200
    mutated = base.copy()
    mutated.iloc[t:, mutated.columns.get_indexer(["high", "low", "close", "volume"])] *= 3.0
    after = det.scan(decision_frame(mutated))
    # decision at row t sees only data up to t-1 (open[t] untouched here)
    assert full.iloc[: t + 1].tolist() == after.iloc[: t + 1].tolist()


def test_normalise_name_alias_word_boundary_positive_cases():
    assert normalise_name("ORB setup") == "acilis araligi"
    assert normalise_name("the opening range breakout") == "acilis araligi"
    assert normalise_name("absorb") != "acilis araligi"
