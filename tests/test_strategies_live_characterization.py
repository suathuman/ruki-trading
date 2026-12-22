"""Characterization: canli yoldaki TUM stratejilerin ortak sozlesmesi + esikleri.

Amac sabitlemek (davranisi degistirmek degil):
  * esik degerlerinde dahil/haric (inclusive/exclusive) davranisi,
  * stop her zaman ZARAR tarafinda, hedef KAR tarafinda (long ve short),
  * guven [0, 1] ve max_confidence() ustune cikmaz,
  * gerekli ozellik NaN/eksikse sinyal URETILMEZ (Bolum 10.1),
  * rejim kapisi (CRISIS hicbirinde acik degil),
  * look-ahead yok: strateji yalnizca `ctx.decision` satirini (ve extras) okur.

Bilinen sapmalar `xfail(strict=True)` ile isaretlidir; duzelince test
"XPASS(strict)" ile kirilir ve isaret kaldirilir.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from types import SimpleNamespace

import pandas as pd
import pytest

from src.config.schema import Regime
from src.core.types import Direction, MarketContext
from src.strategies.base import (
    MAX_STRATEGY_PARAMS,
    Strategy,
    StrategyParams,
    StrategyRegistry,
    build_default_registry,
)
from src.strategies.core_portfolio import CorePortfolio, CorePortfolioParams
from src.strategies.earnings_drift import EarningsDrift, EarningsDriftParams
from src.strategies.earnings_miss import EarningsMiss, EarningsMissParams
from src.strategies.insider_cluster import InsiderCluster
from src.strategies.mean_reversion import MeanReversion, MeanReversionParams
from src.strategies.momentum_rank import MomentumRank, MomentumRankParams
from src.strategies.news_reaction import NewsReaction, NewsReactionParams
from src.strategies.trend_breakout import TrendBreakout, TrendBreakoutParams
from tests.conftest import MID_SESSION

LONG, SHORT = Direction.LONG, Direction.SHORT


def _ctx(
    features: dict,
    regime: Regime = Regime.TREND,
    ref: float = 100.0,
    extras: dict | None = None,
    **kw,
) -> MarketContext:
    return MarketContext(
        ticker="TEST",
        ts=MID_SESSION,
        decision=pd.Series(features, dtype=float),
        regime=regime,
        reference_price=ref,
        extras=extras or {},
        **kw,
    )


# --------------------------------------------------------------------------
# Ates eden baglam fabrikalari (her biri sinyal URETIR; testler tek alani bozar)
# --------------------------------------------------------------------------


def trend_ctx(direction=LONG, **over):
    f = {"atr_14": 2.0, "prev_close": 100.0, "adx": 30.0, "rel_volume": 2.0}
    if direction is LONG:
        f.update(dc_upper=99.0, dc_lower=80.0, plus_di=30.0, minus_di=10.0)
    else:
        f.update(dc_upper=120.0, dc_lower=101.0, plus_di=10.0, minus_di=30.0)
    f.update(over.pop("features", {}))
    return _ctx(f, over.pop("regime", Regime.TREND), **over)


def mr_ctx(direction=LONG, **over):
    f = {
        "atr_14": 1.0,
        "adx": 15.0,
        "bb_width": 0.05,
        "bb_mid": 105.0,
        "bb_lower": 100.0,
        "bb_upper": 110.0,
    }
    if direction is LONG:
        f.update(rsi_14=25.0, prev_close=99.0)
        ref = 99.0
    else:
        f.update(rsi_14=75.0, prev_close=111.0)
        ref = 111.0
    f.update(over.pop("features", {}))
    return _ctx(f, over.pop("regime", Regime.RANGE), ref=over.pop("ref", ref), **over)


def news_ctx(direction=LONG, **over):
    s = direction.sign
    f = {"atr_14": 2.0, "prev_close": 100.0, "rel_volume": 3.0, "ret_1": 0.01 * s}
    f.update(over.pop("features", {}))
    kw = {"news_importance": 0.8, "news_score": 0.6 * s}
    kw.update(over)
    return _ctx(f, kw.pop("regime", Regime.TREND), **kw)


def core_ctx(direction=LONG, **over):
    f = {"ema_200": 90.0, "prev_close": 100.0, "atr_14": 2.0, "ret_20": 0.05}
    f.update(over.pop("features", {}))
    return _ctx(f, over.pop("regime", Regime.TREND), **over)


def mom_ctx(direction=LONG, **over):
    f = {"atr_14": 2.0, "prev_close": 100.0, "ret_20": 0.05}
    f.update(over.pop("features", {}))
    extras = {"momentum_rank": 1, "momentum_universe_size": 50}
    extras.update(over.pop("extras", {}))
    return _ctx(f, over.pop("regime", Regime.TREND), extras=extras, **over)


def drift_ctx(direction=LONG, **over):
    f = {"atr_14": 2.0, "prev_close": 100.0, "rel_volume": 1.5}
    f.update(over.pop("features", {}))
    extras = {"sue": 3.0, "days_since_filing": 1}
    extras.update(over.pop("extras", {}))
    return _ctx(f, over.pop("regime", Regime.TREND), extras=extras, **over)


def miss_ctx(direction=SHORT, **over):
    f = {"atr_14": 2.0, "prev_close": 100.0, "rel_volume": 1.5}
    f.update(over.pop("features", {}))
    extras = {"sue": -3.0, "days_since_filing": 1}
    extras.update(over.pop("extras", {}))
    return _ctx(f, over.pop("regime", Regime.TREND), extras=extras, **over)


def insider_ctx(direction=LONG, **over):
    f = {"atr_14": 2.0, "prev_close": 100.0}
    f.update(over.pop("features", {}))
    extras = {"insider_buyers": 1, "insider_days_since_filing": 1}
    extras.update(over.pop("extras", {}))
    return _ctx(f, over.pop("regime", Regime.TREND), extras=extras, **over)


@dataclass(frozen=True)
class Case:
    key: str
    strategy: Strategy
    build: object
    directions: tuple
    required_features: tuple
    required_extras: tuple
    uses_prev_close_fallback: bool = True


CASES = [
    Case(
        "trend_breakout",
        TrendBreakout(),
        trend_ctx,
        (LONG, SHORT),
        ("dc_upper", "dc_lower", "atr_14", "adx", "rel_volume", "prev_close"),
        (),
    ),
    Case(
        "mean_reversion",
        MeanReversion(),
        mr_ctx,
        (LONG, SHORT),
        ("rsi_14", "bb_lower", "bb_upper", "bb_mid", "atr_14", "prev_close", "adx", "bb_width"),
        (),
    ),
    Case(
        "news_reaction",
        NewsReaction(),
        news_ctx,
        (LONG, SHORT),
        ("atr_14", "prev_close", "rel_volume", "ret_1"),
        (),
    ),
    Case(
        "core_portfolio",
        CorePortfolio(),
        core_ctx,
        (LONG,),
        ("ema_200", "prev_close", "atr_14", "ret_20"),
        (),
    ),
    Case(
        "momentum_rank",
        MomentumRank(),
        mom_ctx,
        (LONG,),
        ("atr_14", "prev_close", "ret_20"),
        ("momentum_rank", "momentum_universe_size"),
    ),
    Case(
        "earnings_drift",
        EarningsDrift(),
        drift_ctx,
        (LONG,),
        ("atr_14", "prev_close", "rel_volume"),
        ("sue", "days_since_filing"),
    ),
    Case(
        "earnings_miss",
        EarningsMiss(),
        miss_ctx,
        (SHORT,),
        ("atr_14", "prev_close", "rel_volume"),
        ("sue", "days_since_filing"),
    ),
    Case(
        "insider_cluster",
        InsiderCluster(),
        insider_ctx,
        (LONG,),
        ("atr_14",),
        ("insider_buyers", "insider_days_since_filing"),
        False,
    ),
]
CASE_IDS = [c.key for c in CASES]
DIR_CASES = [(c, d) for c in CASES for d in c.directions]
DIR_IDS = [f"{c.key}-{d.value}" for c, d in DIR_CASES]


def _fire(case: Case, direction: Direction, **over):
    return case.strategy.evaluate(case.build(direction, **over))


# --------------------------------------------------------------------------
# Ortak sozlesme (tum stratejiler)
# --------------------------------------------------------------------------


@pytest.mark.parametrize(("case", "direction"), DIR_CASES, ids=DIR_IDS)
def test_baseline_fires_with_correct_direction_and_geometry(case, direction):
    sig = _fire(case, direction)
    assert sig is not None, "fabrika baglami sinyal uretmeli (testin on kosulu)"
    assert sig.direction is direction
    assert sig.strategy == case.strategy.name == case.key
    assert sig.strategy_version == case.strategy.version()
    assert sig.ts == MID_SESSION
    assert sig.regime in case.strategy.active_regimes()
    # Stop ZARAR tarafinda, hedef KAR tarafinda, mesafeler pozitif.
    sign = direction.sign
    assert sign * (sig.entry_price - sig.stop_price) > 0
    assert sign * (sig.target_price - sig.entry_price) > 0
    assert sig.stop_price > 0 and sig.target_price > 0
    assert sig.stop_distance > 0 and sig.reward_risk > 0
    # Gerekce ex-ante dolu (Bolum 17.1).
    assert sig.rationale.neden_calismali.strip()
    assert sig.rationale.neden_yanilmis_olurum.strip()


@pytest.mark.parametrize(("case", "direction"), DIR_CASES, ids=DIR_IDS)
def test_confidence_within_unit_interval_and_declared_max(case, direction):
    sig = _fire(case, direction)
    assert 0.0 <= sig.confidence <= 1.0
    assert sig.confidence <= case.strategy.max_confidence() + 1e-12
    assert 0.0 < case.strategy.max_confidence() <= 1.0


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            c,
            marks=pytest.mark.xfail(
                strict=True,
                reason="BUG: insider_cluster.py:178 evaluate() never calls is_active_in(); "
                "fires in CRISIS despite active_regimes() excluding it. Live impact is "
                "contained only because the aggregator zeroes CRISIS (signals/aggregator.py).",
            ),
        )
        if c.key == "insider_cluster"
        else c
        for c in CASES
    ],
    ids=CASE_IDS,
)
def test_crisis_regime_never_active_and_gates_signal(case):
    assert Regime.CRISIS not in case.strategy.active_regimes()
    d = case.directions[0]
    for regime in Regime:
        sig = _fire(case, d, regime=regime)
        if regime in case.strategy.active_regimes() and case.key not in (
            "trend_breakout",
            "mean_reversion",
        ):
            assert sig is not None, regime
        if regime not in case.strategy.active_regimes():
            assert sig is None, regime
        assert case.strategy.is_active_in(regime) is (regime in case.strategy.active_regimes())


def test_regime_sets_pinned():
    expected = {
        "trend_breakout": {Regime.TREND, Regime.HIGH_VOL},
        "mean_reversion": {Regime.RANGE},
        "momentum_rank": {Regime.TREND},
        "core_portfolio": {Regime.TREND, Regime.RANGE},
        "news_reaction": {Regime.TREND, Regime.RANGE, Regime.HIGH_VOL},
        "earnings_drift": {Regime.TREND, Regime.RANGE, Regime.HIGH_VOL},
        "earnings_miss": {Regime.TREND, Regime.RANGE, Regime.HIGH_VOL},
        "insider_cluster": {Regime.TREND, Regime.RANGE, Regime.HIGH_VOL},
    }
    for c in CASES:
        assert c.strategy.active_regimes() == expected[c.key], c.key


def _feature_cases():
    for c in CASES:
        for name in c.required_features:
            yield pytest.param(c, name, id=f"{c.key}-{name}")


@pytest.mark.parametrize(("case", "name"), list(_feature_cases()))
def test_missing_or_nan_required_feature_abstains(case, name):
    d = case.directions[0]
    ctx = case.build(d)
    assert case.strategy.evaluate(ctx) is not None
    nan_ctx = case.build(d)
    nan_ctx.decision[name] = float("nan")
    assert case.strategy.evaluate(nan_ctx) is None
    missing = case.build(d)
    missing.decision = missing.decision.drop(name)
    assert case.strategy.evaluate(missing) is None


def _extra_cases():
    for c in CASES:
        for name in c.required_extras:
            yield pytest.param(c, name, id=f"{c.key}-{name}")


@pytest.mark.parametrize(("case", "name"), list(_extra_cases()))
def test_missing_required_extra_abstains(case, name):
    d = case.directions[0]
    ctx = case.build(d)
    del ctx.extras[name]
    assert case.strategy.evaluate(ctx) is None


@pytest.mark.parametrize("bad_atr", [0.0, -1.0])
@pytest.mark.parametrize(("case", "direction"), DIR_CASES, ids=DIR_IDS)
def test_nonpositive_atr_abstains(case, direction, bad_atr):
    assert _fire(case, direction, features={"atr_14": bad_atr}) is None


@pytest.mark.parametrize(("case", "direction"), DIR_CASES, ids=DIR_IDS)
def test_negative_reference_price_abstains(case, direction):
    assert _fire(case, direction, ref=-5.0) is None


@pytest.mark.parametrize(
    "case", [c for c in CASES if c.uses_prev_close_fallback], ids=lambda c: c.key
)
def test_zero_reference_price_falls_back_to_prev_close(case):
    d = case.directions[0]
    base = _fire(case, d)
    prev_close = case.build(d).feature("prev_close")
    sig = _fire(case, d, ref=0.0)
    assert sig is not None and sig.entry_price == prev_close
    # fabrika ref'i prev_close'a esit olmayan stratejilerde fark gorunur kalir
    assert base is not None


def test_insider_cluster_requires_reference_price():
    assert _fire(CASES[-1], LONG, ref=0.0) is None


@pytest.mark.parametrize(("case", "direction"), DIR_CASES, ids=DIR_IDS)
def test_no_lookahead_ignores_history_and_unrelated_columns(case, direction):
    """Strateji yalnizca decision satiri + extras'i okur (history/ham mum degil)."""
    clean = _fire(case, direction)
    poisoned_history = pd.DataFrame(
        {"open": [1e9], "high": [1e9], "low": [-1e9], "close": [1e9], "volume": [1e12]}
    )
    ctx = case.build(direction, history=poisoned_history)
    ctx.decision = pd.concat(
        [ctx.decision, pd.Series({"close": 1e9, "high": 1e9, "future_ret": 9.9, "next_open": 1e9})]
    )
    assert case.strategy.evaluate(ctx) == clean


@pytest.mark.parametrize(("case", "direction"), DIR_CASES, ids=DIR_IDS)
def test_evaluate_is_pure(case, direction):
    ctx = case.build(direction)
    before = ctx.decision.copy()
    extras_before = dict(ctx.extras)
    a = case.strategy.evaluate(ctx)
    b = case.strategy.evaluate(ctx)
    assert a == b
    pd.testing.assert_series_equal(ctx.decision, before)
    assert ctx.extras == extras_before


# --------------------------------------------------------------------------
# trend_breakout
# --------------------------------------------------------------------------


@pytest.mark.parametrize(("adx", "fires"), [(25.0, True), (24.999, False), (60.0, True)])
def test_trend_adx_threshold_inclusive(adx, fires):
    assert (TrendBreakout().evaluate(trend_ctx(features={"adx": adx})) is not None) is fires


@pytest.mark.parametrize(("rv", "fires"), [(1.5, True), (1.4999, False)])
def test_trend_rel_volume_threshold_inclusive(rv, fires):
    assert (TrendBreakout().evaluate(trend_ctx(features={"rel_volume": rv})) is not None) is fires


def test_trend_breakout_level_is_strict_inequality():
    s = TrendBreakout()
    assert s.evaluate(trend_ctx(LONG, features={"dc_upper": 100.0})) is None  # == upper
    assert s.evaluate(trend_ctx(LONG, features={"dc_upper": 99.999})) is not None
    assert s.evaluate(trend_ctx(SHORT, features={"dc_lower": 100.0})) is None
    assert s.evaluate(trend_ctx(SHORT, features={"dc_lower": 100.001})) is not None


def test_trend_inside_channel_no_signal():
    assert (
        TrendBreakout().evaluate(trend_ctx(features={"dc_upper": 120.0, "dc_lower": 80.0})) is None
    )


def test_trend_di_tie_blocks_both_directions():
    s = TrendBreakout()
    assert s.evaluate(trend_ctx(LONG, features={"plus_di": 20.0, "minus_di": 20.0})) is None
    assert s.evaluate(trend_ctx(SHORT, features={"plus_di": 20.0, "minus_di": 20.0})) is None


def test_trend_di_disagreement_blocks():
    s = TrendBreakout()
    assert s.evaluate(trend_ctx(LONG, features={"plus_di": 5.0, "minus_di": 30.0})) is None
    assert s.evaluate(trend_ctx(SHORT, features={"plus_di": 30.0, "minus_di": 5.0})) is None


def test_trend_missing_di_does_not_block():
    s = TrendBreakout()
    for d in (LONG, SHORT):
        ctx = trend_ctx(d)
        ctx.decision = ctx.decision.drop(["plus_di", "minus_di"])
        assert s.evaluate(ctx) is not None


def test_trend_geometry_trail_and_no_fixed_target():
    sig = TrendBreakout().evaluate(trend_ctx(LONG))
    assert sig.stop_price == pytest.approx(100.0 - 2.0 * 2.0)
    assert sig.target_price == pytest.approx(100.0 + 20.0 * 2.0)
    assert sig.trail_atr == TrendBreakoutParams().trail_atr_multiple == 2.5
    assert sig.features["breakout_level"] == 99.0
    short = TrendBreakout().evaluate(trend_ctx(SHORT))
    assert short.stop_price == pytest.approx(104.0)
    assert short.target_price == pytest.approx(60.0)
    assert short.features["breakout_level"] == 101.0


def test_trend_short_target_floored_at_5pct_of_entry():
    sig = TrendBreakout().evaluate(trend_ctx(SHORT, features={"atr_14": 10.0}))
    assert sig.target_price == pytest.approx(5.0)  # max(100-200, 100*0.05)
    assert sig.stop_price == pytest.approx(120.0)


@pytest.mark.parametrize(
    ("adx", "rv", "expected"),
    [
        (25.0, 1.5, 0.45),  # esiklerde taban
        (37.5, 1.5, 0.45 + 0.125),  # adx bileseni yarim
        (25.0, 2.5, 0.45 + 0.075),  # hacim bileseni yarim
        (50.0, 3.5, 0.85),  # ikisi de doygun
        (90.0, 20.0, 0.85),  # asiri deger tavani asmaz
    ],
)
def test_trend_confidence_formula(adx, rv, expected):
    sig = TrendBreakout().evaluate(trend_ctx(features={"adx": adx, "rel_volume": rv}))
    assert sig.confidence == pytest.approx(expected)
    assert TrendBreakout().max_confidence() == 0.85


# --------------------------------------------------------------------------
# mean_reversion
# --------------------------------------------------------------------------


@pytest.mark.parametrize(("rsi", "fires"), [(29.99, True), (30.0, False), (0.0, True)])
def test_mr_long_rsi_strictly_below_oversold(rsi, fires):
    assert (MeanReversion().evaluate(mr_ctx(LONG, features={"rsi_14": rsi})) is not None) is fires


@pytest.mark.parametrize(("rsi", "fires"), [(70.01, True), (70.0, False), (100.0, True)])
def test_mr_short_rsi_strictly_above_overbought(rsi, fires):
    assert (MeanReversion().evaluate(mr_ctx(SHORT, features={"rsi_14": rsi})) is not None) is fires


def test_mr_band_touch_is_inclusive():
    s = MeanReversion()
    assert (
        s.evaluate(mr_ctx(LONG, features={"prev_close": 100.0}, ref=99.0)) is not None
    )  # == lower
    assert s.evaluate(mr_ctx(LONG, features={"prev_close": 100.01}, ref=99.0)) is None
    assert (
        s.evaluate(mr_ctx(SHORT, features={"prev_close": 110.0}, ref=111.0)) is not None
    )  # == upper
    assert s.evaluate(mr_ctx(SHORT, features={"prev_close": 109.99}, ref=111.0)) is None


@pytest.mark.parametrize(("adx", "fires"), [(20.0, True), (20.001, False), (0.0, True)])
def test_mr_adx_ceiling_inclusive(adx, fires):
    assert (MeanReversion().evaluate(mr_ctx(features={"adx": adx})) is not None) is fires


@pytest.mark.parametrize(("w", "fires"), [(0.02, True), (0.0199, False)])
def test_mr_bb_width_floor_inclusive(w, fires):
    assert (MeanReversion().evaluate(mr_ctx(features={"bb_width": w})) is not None) is fires


@pytest.mark.parametrize("regime", [Regime.TREND, Regime.HIGH_VOL, Regime.CRISIS])
def test_mr_only_in_range_regime(regime):
    assert MeanReversion().evaluate(mr_ctx(regime=regime)) is None


def test_mr_target_is_band_mid_and_stop_is_atr_multiple():
    sig = MeanReversion().evaluate(mr_ctx(LONG))
    assert sig.target_price == 105.0
    assert sig.stop_price == pytest.approx(99.0 - 1.25 * 1.0)
    assert sig.features["bb_band"] == 100.0
    short = MeanReversion().evaluate(mr_ctx(SHORT))
    assert short.target_price == 105.0
    assert short.stop_price == pytest.approx(111.0 + 1.25)


def test_mr_target_on_wrong_side_of_entry_abstains():
    # Canli referans fiyat bant ortasinin ustune siçradi: firsat kapandi.
    assert MeanReversion().evaluate(mr_ctx(LONG, ref=105.0)) is None
    assert MeanReversion().evaluate(mr_ctx(LONG, ref=106.0)) is None
    assert MeanReversion().evaluate(mr_ctx(SHORT, ref=105.0)) is None
    assert MeanReversion().evaluate(mr_ctx(SHORT, ref=104.0)) is None


def test_mr_missing_bb_width_abstains_even_though_not_in_has():
    ctx = mr_ctx()
    ctx.decision = ctx.decision.drop("bb_width")
    assert MeanReversion().evaluate(ctx) is None


@pytest.mark.parametrize(
    ("rsi", "expected"),
    [(29.99, 0.4 + 0.35 * (20.01 / 50)), (20.0, 0.4 + 0.35 * 0.6), (0.0, 0.75)],
)
def test_mr_confidence_formula(rsi, expected):
    sig = MeanReversion().evaluate(mr_ctx(LONG, features={"rsi_14": rsi}))
    assert sig.confidence == pytest.approx(expected, abs=1e-4)
    assert MeanReversion().max_confidence() == 0.80


def test_mr_params_defaults_pinned():
    p = MeanReversionParams()
    assert (p.rsi_oversold, p.rsi_overbought, p.atr_stop_multiple, p.max_adx, p.min_bb_width) == (
        30.0,
        70.0,
        1.25,
        20.0,
        0.02,
    )


# --------------------------------------------------------------------------
# news_reaction
# --------------------------------------------------------------------------


@pytest.mark.parametrize(("imp", "fires"), [(0.6, True), (0.5999, False), (1.0, True)])
def test_news_importance_threshold_inclusive(imp, fires):
    assert (NewsReaction().evaluate(news_ctx(news_importance=imp)) is not None) is fires


@pytest.mark.parametrize(
    ("score", "fires"), [(0.4, True), (0.3999, False), (-0.4, True), (-0.3999, False), (0.0, False)]
)
def test_news_abs_direction_threshold_inclusive(score, fires):
    ret = 0.01 if score > 0 else -0.01
    ctx = news_ctx(news_score=score, features={"ret_1": ret})
    assert (NewsReaction().evaluate(ctx) is not None) is fires


@pytest.mark.parametrize(("rv", "fires"), [(2.0, True), (1.9999, False)])
def test_news_rel_volume_threshold_inclusive(rv, fires):
    assert (NewsReaction().evaluate(news_ctx(features={"rel_volume": rv})) is not None) is fires


@pytest.mark.parametrize("direction", [LONG, SHORT])
def test_news_price_confirmation_required_and_zero_return_blocks(direction):
    s = NewsReaction()
    assert s.evaluate(news_ctx(direction, features={"ret_1": 0.0})) is None
    assert s.evaluate(news_ctx(direction, features={"ret_1": -0.01 * direction.sign})) is None
    assert s.evaluate(news_ctx(direction)) is not None


@pytest.mark.parametrize("regime", [Regime.CRISIS])
def test_news_crisis_gated(regime):
    assert NewsReaction().evaluate(news_ctx(regime=regime)) is None


def test_news_geometry_is_2_atr_stop_3_atr_target():
    for d in (LONG, SHORT):
        sig = NewsReaction().evaluate(news_ctx(d))
        s = d.sign
        assert sig.stop_price == pytest.approx(100.0 - s * 4.0)
        assert sig.target_price == pytest.approx(100.0 + s * 6.0)
        assert sig.reward_risk == pytest.approx(1.5)


@pytest.mark.parametrize(
    ("imp", "rv", "expected"),
    [
        (0.6, 2.0, 0.35 + 0.25 * 0.6),
        (0.8, 3.5, 0.35 + 0.25 * 0.8 + 0.15 * 0.5),
        (1.0, 5.0, 0.75),
        (2.0, 50.0, 0.75),  # importance > 1 olsa da tavan
    ],
)
def test_news_confidence_formula_and_cap(imp, rv, expected):
    sig = NewsReaction().evaluate(news_ctx(news_importance=imp, features={"rel_volume": rv}))
    assert sig.confidence == pytest.approx(expected, abs=1e-4)
    assert NewsReaction().max_confidence() == 0.75


def test_news_headline_truncated_in_rationale():
    sig = NewsReaction().evaluate(news_ctx(news_headline="X" * 200))
    assert "X" * 60 in sig.rationale.neden_calismali
    assert "X" * 61 not in sig.rationale.neden_calismali


def test_news_params_defaults_pinned():
    p = NewsReactionParams()
    assert (p.min_importance, p.min_abs_direction, p.min_relative_volume) == (0.6, 0.4, 2.0)


@pytest.mark.xfail(
    strict=True,
    reason="BUG: news_reaction.py:61-64 `abs(nan) < 0.4` is False, so NaN news_score passes the "
    "gate; `nan > 0` is False -> SHORT at confidence 0.75. NaN direction must abstain.",
)
def test_news_nan_score_must_abstain():
    ctx = news_ctx(SHORT, news_score=float("nan"))
    assert NewsReaction().evaluate(ctx) is None


@pytest.mark.xfail(
    strict=True,
    reason="BUG: news_reaction.py:59 `nan < 0.6` is False, so NaN news_importance passes the gate "
    "and min(0.75, nan) == 0.75 -> max-confidence signal.",
)
def test_news_nan_importance_must_abstain():
    assert NewsReaction().evaluate(news_ctx(LONG, news_importance=float("nan"))) is None


# --------------------------------------------------------------------------
# core_portfolio
# --------------------------------------------------------------------------


def test_core_is_long_only_and_below_ema_abstains():
    assert CorePortfolio().evaluate(core_ctx(features={"prev_close": 89.99})) is None


def test_core_threshold_at_exactly_ema_is_inclusive():
    s = CorePortfolio()
    assert s.evaluate(core_ctx(features={"ema_200": 100.0, "prev_close": 100.0})) is not None
    assert s.evaluate(core_ctx(features={"ema_200": 100.0001, "prev_close": 100.0})) is None


def test_core_ret20_threshold_inclusive():
    s = CorePortfolio()
    assert s.evaluate(core_ctx(features={"ret_20": 0.0})) is not None
    assert s.evaluate(core_ctx(features={"ret_20": -0.0001})) is None


def test_core_nonpositive_ema_abstains():
    assert CorePortfolio().evaluate(core_ctx(features={"ema_200": 0.0})) is None
    assert CorePortfolio().evaluate(core_ctx(features={"ema_200": -5.0})) is None


@pytest.mark.parametrize("regime", [Regime.HIGH_VOL, Regime.CRISIS])
def test_core_inactive_regimes(regime):
    assert CorePortfolio().evaluate(core_ctx(regime=regime)) is None


def test_core_geometry_and_confidence():
    sig = CorePortfolio().evaluate(core_ctx())
    assert sig.stop_price == pytest.approx(100.0 - 4.0 * 2.0)
    assert sig.target_price == pytest.approx(100.0 + 12.0 * 2.0)
    assert sig.reward_risk == pytest.approx(3.0)
    above = (100.0 - 90.0) / 90.0
    assert sig.confidence == pytest.approx(0.45 + above, abs=1e-4)
    # cok uzak: tavan 0.70
    far = CorePortfolio().evaluate(core_ctx(features={"ema_200": 50.0}))
    assert far.confidence == 0.70 == CorePortfolio().max_confidence()


def test_core_custom_trend_ema_param_is_read():
    s = CorePortfolio(CorePortfolioParams(trend_ema="ema_50"))
    ctx = core_ctx(features={"ema_50": 95.0})
    ctx.decision = ctx.decision.drop("ema_200")
    assert s.evaluate(ctx) is not None


# --------------------------------------------------------------------------
# momentum_rank
# --------------------------------------------------------------------------


def test_momentum_rank_threshold_inclusive_at_top_n():
    s = MomentumRank()
    assert s.evaluate(mom_ctx(extras={"momentum_rank": 5})) is not None
    assert s.evaluate(mom_ctx(extras={"momentum_rank": 6})) is None


def test_momentum_relative_strength_gate():
    s = MomentumRank()
    assert s.evaluate(mom_ctx(relative_strength=0.0)) is not None  # == min -> gecer
    assert s.evaluate(mom_ctx(relative_strength=-0.0001)) is None
    assert s.evaluate(mom_ctx(relative_strength=None)) is not None  # bilinmiyor: engellemez


@pytest.mark.parametrize("m", [0.0, -0.01])
def test_momentum_nonpositive_lookback_return_abstains(m):
    assert MomentumRank().evaluate(mom_ctx(features={"ret_20": m})) is None


@pytest.mark.parametrize("regime", [Regime.RANGE, Regime.HIGH_VOL, Regime.CRISIS])
def test_momentum_trend_only(regime):
    assert MomentumRank().evaluate(mom_ctx(regime=regime)) is None


@pytest.mark.parametrize(
    ("rank", "expected"), [(1, 0.40 + 0.35), (3, 0.40 + 0.35 * 0.6), (5, 0.40 + 0.35 * 0.2)]
)
def test_momentum_confidence_by_rank(rank, expected):
    sig = MomentumRank().evaluate(mom_ctx(extras={"momentum_rank": rank}))
    assert sig.confidence == pytest.approx(expected, abs=1e-4)


def test_momentum_geometry():
    sig = MomentumRank().evaluate(mom_ctx())
    assert sig.stop_price == pytest.approx(96.0)
    assert sig.target_price == pytest.approx(108.0)
    assert sig.reward_risk == pytest.approx(2.0)


def test_momentum_custom_lookback_feature_is_used():
    s = MomentumRank(MomentumRankParams(lookback="ret_5"))
    ctx = mom_ctx(features={"ret_5": 0.02})
    assert s.evaluate(ctx) is not None
    ctx.decision = ctx.decision.drop("ret_5")
    assert s.evaluate(ctx) is None


@pytest.mark.xfail(
    strict=True,
    reason="BUG: momentum_rank.py:62 `nan > top_n` is False so a NaN rank passes the cutoff; "
    "min(0.80, nan) == 0.80 -> max-confidence long on an unranked symbol.",
)
def test_momentum_nan_rank_must_abstain():
    assert MomentumRank().evaluate(mom_ctx(extras={"momentum_rank": float("nan")})) is None


# --------------------------------------------------------------------------
# earnings_drift / earnings_miss / insider_cluster (esik sinirlari)
# --------------------------------------------------------------------------


def test_drift_sue_threshold_inclusive_and_window_bounds():
    s, p = EarningsDrift(), EarningsDriftParams()
    assert s.evaluate(drift_ctx(extras={"sue": p.min_sue})) is not None
    assert s.evaluate(drift_ctx(extras={"sue": p.min_sue - 1e-9})) is None
    assert s.evaluate(drift_ctx(extras={"days_since_filing": 0})) is not None
    assert s.evaluate(drift_ctx(extras={"days_since_filing": p.max_days_since_filing})) is not None
    assert s.evaluate(drift_ctx(extras={"days_since_filing": p.max_days_since_filing + 1})) is None
    assert s.evaluate(drift_ctx(extras={"days_since_filing": -1})) is None


def test_drift_rel_volume_threshold_inclusive():
    p = EarningsDriftParams()
    s = EarningsDrift()
    assert s.evaluate(drift_ctx(features={"rel_volume": p.min_relative_volume})) is not None
    assert s.evaluate(drift_ctx(features={"rel_volume": p.min_relative_volume - 1e-6})) is None


def test_drift_stop_must_stay_positive():
    # ATR cok buyuk -> stop <= 0 -> abstain (guard var; digerlerinde yok, bkz. xfail'ler)
    assert EarningsDrift().evaluate(drift_ctx(features={"atr_14": 40.0})) is None


def test_drift_confidence_ramp_and_saturation():
    p = EarningsDriftParams()
    lo = EarningsDrift().evaluate(drift_ctx(extras={"sue": p.min_sue}))
    hi = EarningsDrift().evaluate(drift_ctx(extras={"sue": p.min_sue + 10}))
    assert lo.confidence == pytest.approx(0.45)
    assert hi.confidence == pytest.approx(0.60) == EarningsDrift().max_confidence()
    assert hi.max_holding_days == p.holding_days
    assert hi.target_price == pytest.approx(115.0)
    assert hi.stop_price == pytest.approx(100.0 - p.stop_atr_multiple * 2.0)


def test_miss_sue_threshold_inclusive_and_window_bounds():
    s, p = EarningsMiss(), EarningsMissParams()
    assert s.evaluate(miss_ctx(extras={"sue": p.max_sue})) is not None
    assert s.evaluate(miss_ctx(extras={"sue": p.max_sue + 1e-9})) is None
    assert s.evaluate(miss_ctx(extras={"days_since_filing": 0})) is not None
    assert s.evaluate(miss_ctx(extras={"days_since_filing": p.max_days_since_filing})) is not None
    assert s.evaluate(miss_ctx(extras={"days_since_filing": p.max_days_since_filing + 1})) is None
    assert s.evaluate(miss_ctx(extras={"days_since_filing": -1})) is None


def test_miss_rel_volume_threshold_and_short_geometry():
    p = EarningsMissParams()
    s = EarningsMiss()
    assert s.evaluate(miss_ctx(features={"rel_volume": p.min_relative_volume})) is not None
    assert s.evaluate(miss_ctx(features={"rel_volume": p.min_relative_volume - 1e-6})) is None
    sig = s.evaluate(miss_ctx())
    assert sig.stop_price == pytest.approx(100.0 + p.stop_atr_multiple * 2.0)
    assert sig.target_price == pytest.approx(85.0)
    assert sig.confidence <= s.max_confidence()


def test_miss_confidence_ramp_and_saturation():
    p = EarningsMissParams()
    lo = EarningsMiss().evaluate(miss_ctx(extras={"sue": p.max_sue}))
    hi = EarningsMiss().evaluate(miss_ctx(extras={"sue": p.max_sue - 10}))
    assert lo.confidence == pytest.approx(0.45)
    assert hi.confidence == pytest.approx(0.60)


def test_insider_boundaries_and_garbage_inputs():
    s = InsiderCluster()
    assert s.evaluate(insider_ctx(extras={"insider_buyers": 0})) is None  # < min_buyers
    assert s.evaluate(insider_ctx(extras={"insider_days_since_filing": 5})) is not None
    assert s.evaluate(insider_ctx(extras={"insider_days_since_filing": 6})) is None
    assert s.evaluate(insider_ctx(extras={"insider_buyers": "abc"})) is None
    assert s.evaluate(insider_ctx(extras={"insider_days_since_filing": "x"})) is None
    assert s.evaluate(insider_ctx(extras={"insider_buyers": None})) is None


def test_insider_confidence_saturates_at_max():
    s = InsiderCluster()
    assert s.evaluate(insider_ctx(extras={"insider_buyers": 1})).confidence == pytest.approx(0.50)
    assert s.evaluate(insider_ctx(extras={"insider_buyers": 99})).confidence == 0.70


def test_insider_stop_below_zero_abstains():
    assert InsiderCluster().evaluate(insider_ctx(features={"atr_14": 40.0})) is None


# --------------------------------------------------------------------------
# Bilinen sapma: ATR/fiyat orani buyukse Signal.__post_init__ ValueError firlatir
# (strateji "abstain" yerine PATLAR). Canli yolda _safe_eval yakalar; etkisi
# strategy_errors sayaci + log gurultusu, islem acilmaz.
# --------------------------------------------------------------------------


_WIDE = pytest.mark.xfail(
    strict=True,
    raises=ValueError,
    reason="BUG: no `stop > 0` / `target > 0` guard (earnings_drift.py:193 and "
    "insider_cluster.py have one); Signal.__post_init__ raises 'fiyatlar pozitif olmali' "
    "instead of the strategy returning None.",
)


@_WIDE
def test_trend_long_wide_atr_should_abstain_not_raise():
    # stop = 100 - 2*60 = -20  (trend_breakout.py:96)
    assert TrendBreakout().evaluate(trend_ctx(LONG, features={"atr_14": 60.0})) is None


@_WIDE
def test_mean_reversion_long_wide_atr_should_abstain_not_raise():
    # stop = 99 - 1.25*100 < 0  (mean_reversion.py:85)
    assert MeanReversion().evaluate(mr_ctx(LONG, features={"atr_14": 100.0})) is None


@_WIDE
def test_news_short_wide_atr_should_abstain_not_raise():
    # target = 100 - 3*40 = -20  (news_reaction.py:80)
    assert NewsReaction().evaluate(news_ctx(SHORT, features={"atr_14": 40.0})) is None


@_WIDE
def test_core_wide_atr_should_abstain_not_raise():
    # stop = 100 - 4*30 = -20  (core_portfolio.py:73)
    assert CorePortfolio().evaluate(core_ctx(features={"atr_14": 30.0})) is None


@_WIDE
def test_momentum_wide_atr_should_abstain_not_raise():
    # stop = 100 - 2*60 = -20  (momentum_rank.py:76)
    assert MomentumRank().evaluate(mom_ctx(features={"atr_14": 60.0})) is None


# --------------------------------------------------------------------------
# Strategy base / registry (src/strategies/base.py)
# --------------------------------------------------------------------------


def test_default_registry_has_all_eight_unique_names():
    reg = build_default_registry()
    names = {s.name for s in reg.all()}
    assert names == set(CASE_IDS)
    for name in names:
        assert name in reg and reg.get(name).name == name
    assert reg.get("nope") is None and "nope" not in reg


def test_registry_rejects_duplicate_registration():
    reg = StrategyRegistry()
    reg.register(TrendBreakout())
    with pytest.raises(ValueError, match="zaten kayitli"):
        reg.register(TrendBreakout())


def test_registry_enabled_skips_disabled_and_rejects_unregistered():
    reg = build_default_registry()
    cfg = {
        "trend_breakout": SimpleNamespace(enabled=True, params={}),
        "mean_reversion": SimpleNamespace(enabled=False, params={}),
    }
    assert [s.name for s in reg.enabled(cfg)] == ["trend_breakout"]
    with pytest.raises(ValueError, match="kayitli olmayan"):
        reg.enabled({"ghost": SimpleNamespace(enabled=True, params={})})
    # enabled alani olmayan girdi = kapali
    assert reg.enabled({"trend_breakout": SimpleNamespace()}) == []


def test_registry_param_override_clones_without_mutating_registered():
    reg = build_default_registry()
    registered = reg.get("trend_breakout")
    out = reg.enabled({"trend_breakout": SimpleNamespace(enabled=True, params={"min_adx": 40.0})})[
        0
    ]
    assert out is not registered
    assert out.params.min_adx == 40.0
    assert registered.params.min_adx == 25.0
    # override gercekten davranisi degistirir
    assert registered.evaluate(trend_ctx(features={"adx": 30.0})) is not None
    assert out.evaluate(trend_ctx(features={"adx": 30.0})) is None


def test_registry_unknown_param_override_raises_not_swallowed():
    reg = build_default_registry()
    with pytest.raises(ValueError, match="bilinmeyen parametre"):
        reg.enabled({"trend_breakout": SimpleNamespace(enabled=True, params={"min_adxx": 1})})


def test_strategy_param_count_cap_is_enforced():
    @dataclass(frozen=True)
    class TooMany(StrategyParams):
        a: int = 1
        b: int = 2
        c: int = 3
        d: int = 4
        e: int = 5
        f: int = 6

    class Dummy(Strategy):
        name = "dummy"

        def evaluate(self, ctx):
            return None

        def active_regimes(self):
            return set()

        def version(self):
            return "0"

    assert MAX_STRATEGY_PARAMS == 5
    with pytest.raises(ValueError, match="ust sinir"):
        Dummy(TooMany())
    assert repr(Dummy()) == "Dummy(v0)"
    assert Dummy().max_confidence() == 1.0


def test_all_shipped_strategies_within_param_cap():
    for c in CASES:
        assert len(c.strategy.params.as_dict()) <= MAX_STRATEGY_PARAMS, c.key


def test_atr_stop_helper_sign_and_degenerate_atr():
    s = TrendBreakout()
    ctx = trend_ctx()
    assert s._atr_stop(ctx, 100.0, +1, 2.0) == pytest.approx(96.0)
    assert s._atr_stop(ctx, 100.0, -1, 2.0) == pytest.approx(104.0)
    ctx.decision["atr_14"] = 0.0
    assert s._atr_stop(ctx, 100.0, +1, 2.0) is None
    ctx.decision["atr_14"] = math.nan
    assert s._atr_stop(ctx, 100.0, +1, 2.0) is None
