"""Strateji sozlesmesi testleri (Bolum 9.3, 15.2).

En kritik sozlesme:
  "Ayni evaluate() kodu hem backtest, hem paper, hem canlida calisir.
   Ayri kod yazilirsa backtest yalan soyler."

Bu dosya sozlesmenin dort ayagini dogrular:
  1. SAFLIK: evaluate yan etkisiz, deterministik
  2. REJIM: strateji kendi aktif rejimlerinin disinda sinyal uretmez
  3. PARAMETRE SAYISI: <= 5 (overfit korumasi)
  4. SINYAL GECERLILIGI: stop/hedef her zaman dogru tarafta
"""

from __future__ import annotations

import copy

import pandas as pd
import pytest

from src.config.schema import Regime
from src.core.types import Direction, MarketContext
from src.strategies.base import MAX_STRATEGY_PARAMS, build_default_registry


@pytest.fixture
def registry():
    return build_default_registry()


@pytest.fixture
def strategies(registry):
    return registry.all()


def _context(regime: Regime = Regime.TREND, **overrides) -> MarketContext:
    """Tum gostergeleri dolu, gercekci bir karar satiri."""
    base = {
        "ema_9": 104.0, "ema_21": 102.0, "ema_50": 100.0, "ema_200": 95.0,
        "rsi_14": 55.0, "atr_14": 2.0, "atr_pct": 0.02, "atr_percentile": 0.5,
        "bb_mid": 101.0, "bb_upper": 106.0, "bb_lower": 96.0, "bb_width": 0.10,
        "adx": 30.0, "plus_di": 28.0, "minus_di": 15.0,
        "dc_upper": 103.0, "dc_lower": 95.0,
        "obv": 1e6, "rel_volume": 2.0, "vwap": 103.0,
        "ret_1": 0.01, "ret_5": 0.03, "ret_20": 0.08, "realized_vol_20": 0.20,
        "prev_open": 103.0, "prev_high": 106.0, "prev_low": 102.0,
        "prev_close": 105.0, "prev_volume": 2e6, "open": 105.0,
    }
    base.update(overrides)
    from tests.conftest import MID_SESSION

    return MarketContext(
        ticker="TEST", ts=MID_SESSION, decision=pd.Series(base), regime=regime,
        sector="technology", reference_price=105.0,
        news_score=0.8, news_importance=0.8,
        extras={"momentum_rank": 1, "momentum_universe_size": 300},
        relative_strength=0.05,
    )


# --- 1. SAFLIK ------------------------------------------------------------


def test_evaluate_deterministik(strategies):
    """Ayni girdi -> ayni cikti. Rastgelelik veya durum tasiyan strateji,
    backtest ile canliyi ayristirir."""
    ctx = _context()
    for strategy in strategies:
        first = strategy.evaluate(ctx)
        second = strategy.evaluate(ctx)
        if first is None:
            assert second is None
        else:
            assert (first.direction, first.entry_price, first.stop_price,
                    first.target_price, first.confidence) == (
                second.direction, second.entry_price, second.stop_price,
                second.target_price, second.confidence
            )


def test_evaluate_baglami_degistirmez(strategies):
    """Yan etki yasak: ctx.decision degismemeli."""
    ctx = _context()
    snapshot = copy.deepcopy(ctx.decision)
    for strategy in strategies:
        strategy.evaluate(ctx)
    pd.testing.assert_series_equal(snapshot, ctx.decision)


def test_eksik_ozellikte_sinyal_uretmez(strategies):
    """Bolum 10.1: eksik veride 'karar veremiyorum'."""
    empty = MarketContext(
        ticker="TEST", ts=_context().ts, decision=pd.Series(dtype=float),
        regime=Regime.TREND, reference_price=100.0,
    )
    for strategy in strategies:
        assert strategy.evaluate(empty) is None, f"{strategy.name} eksik veriyle sinyal uretti"


# --- 2. REJIM -------------------------------------------------------------


def test_aktif_olmayan_rejimde_sinyal_yok(strategies):
    """Bolum 17.8: strateji 'iyi' degildir, BELIRLI BIR REJIMDE iyidir."""
    for strategy in strategies:
        for regime in Regime:
            if regime in strategy.active_regimes():
                continue
            ctx = _context(regime=regime)
            assert strategy.evaluate(ctx) is None, (
                f"{strategy.name} aktif olmadigi {regime.value} rejiminde sinyal uretti"
            )


def test_hicbir_strateji_krizde_calismaz(strategies):
    """Bolum 8.3: kriz rejiminde YENI POZISYON YOK."""
    for strategy in strategies:
        assert Regime.CRISIS not in strategy.active_regimes(), (
            f"{strategy.name} kriz rejiminde aktif — Bolum 8.3 ihlali"
        )


# --- 3. OVERFIT KORUMASI --------------------------------------------------


def test_parametre_sayisi_sinirli(strategies):
    """Bolum 15.2: strateji basina en fazla 5 parametre."""
    for strategy in strategies:
        count = len(strategy.params.as_dict())
        assert count <= MAX_STRATEGY_PARAMS, (
            f"{strategy.name}: {count} parametre > {MAX_STRATEGY_PARAMS}"
        )


def test_fazla_parametre_kurulumda_reddedilir():
    from dataclasses import dataclass

    from src.strategies.base import Strategy, StrategyParams

    @dataclass(frozen=True)
    class TooMany(StrategyParams):
        a: int = 1
        b: int = 2
        c: int = 3
        d: int = 4
        e: int = 5
        f: int = 6

    class Bad(Strategy):
        name = "bad"

        def evaluate(self, ctx):  # noqa: ANN001, ANN201
            return None

        def active_regimes(self):  # noqa: ANN201
            return set()

        def version(self):  # noqa: ANN201
            return "1.0.0"

    with pytest.raises(ValueError, match="overfit"):
        Bad(TooMany())


# --- 4. SINYAL GECERLILIGI -----------------------------------------------


def test_uretilen_sinyaller_gecerli(strategies):
    """Stop ve hedef HER ZAMAN dogru tarafta.

    Yanlis taraftaki stop = pozisyon aninda stoplanir veya hic stoplanmaz.
    """
    for strategy in strategies:
        for regime in strategy.active_regimes():
            for overrides in ({}, {"rsi_14": 25.0, "adx": 15.0, "prev_close": 95.0, "bb_lower": 96.0}):
                ctx = _context(regime=regime, **overrides)
                signal = strategy.evaluate(ctx)
                if signal is None:
                    continue
                if signal.direction is Direction.LONG:
                    assert signal.stop_price < signal.entry_price < signal.target_price
                else:
                    assert signal.target_price < signal.entry_price < signal.stop_price
                assert 0.0 <= signal.confidence <= 1.0
                assert signal.rationale.neden_calismali.strip()
                assert signal.rationale.neden_yanilmis_olurum.strip()


def test_guven_tavani_bildirilen_degeri_asmaz(strategies):
    """`max_confidence()` gercekten bir tavan olmali — sinyal
    birlestiricinin yapisal sessizlik tespiti buna dayaniyor."""
    for strategy in strategies:
        cap = strategy.max_confidence()
        for regime in strategy.active_regimes():
            for overrides in ({}, {"adx": 45.0, "rel_volume": 6.0}, {"rsi_14": 15.0, "adx": 12.0, "prev_close": 94.0}):
                ctx = _context(regime=regime, **overrides)
                signal = strategy.evaluate(ctx)
                if signal is not None:
                    assert signal.confidence <= cap + 1e-9, (
                        f"{strategy.name} bildirdigi tavani ({cap}) asti: {signal.confidence}"
                    )


def test_surum_semantik(strategies):
    for strategy in strategies:
        parts = strategy.version().split(".")
        assert len(parts) == 3 and all(p.isdigit() for p in parts)


def test_kayit_config_ile_uyumlu(registry, config):
    """Config'te acik olan her strateji kayitli olmali."""
    enabled = registry.enabled(config.strategies)
    assert enabled
    for strategy in enabled:
        assert config.strategies[strategy.name].enabled
