"""Genis tarama testleri (Bolum 7.1).

Tarama sistemin GORDUGU her seyi belirler: buradaki bir hata,
stratejilerin hic gormedigi firsatlar veya hep ayni sembollere takilma
olarak ortaya cikar — ikisi de sessizdir.
"""

from __future__ import annotations

import pandas as pd
import pytest

from src.config.schema import Regime
from src.core.types import MarketContext
from src.data.scanner import Scanner, ScanWeights, score_candidate
from tests.conftest import MID_SESSION


def _ctx(ticker: str = "TEST", **overrides) -> MarketContext:
    base = {
        "rel_volume": 1.0, "adx": 20.0, "atr_pct": 0.02, "ret_5": 0.01,
        "atr_14": 2.0, "prev_close": 100.0,
    }
    base.update(overrides)
    return MarketContext(
        ticker=ticker, ts=MID_SESSION, decision=pd.Series(base),
        regime=Regime.TREND, sector="technology", reference_price=100.0,
    )


@pytest.fixture
def scanner(config) -> Scanner:
    return Scanner(config.universe, {"TEST": "technology"})


# --- Skorlama ------------------------------------------------------------


def test_yuksek_hacim_skoru_artirir():
    low, _ = score_candidate(_ctx(rel_volume=0.5))
    high, _ = score_candidate(_ctx(rel_volume=3.0))
    assert high > low


def test_guclu_trend_skoru_artirir():
    weak, _ = score_candidate(_ctx(adx=10.0))
    strong, _ = score_candidate(_ctx(adx=45.0))
    assert strong > weak


def test_bilesenler_normalize_edilir():
    """ADX (0-100) hacim oranini (0-5) ezmemeli."""
    _, components = score_candidate(_ctx(adx=100.0, rel_volume=10.0))
    for name, value in components.items():
        assert 0.0 <= value <= 1.0, f"{name} normalize edilmemis: {value}"


def test_eksik_ozellik_cokmez():
    ctx = MarketContext(
        ticker="X", ts=MID_SESSION, decision=pd.Series(dtype=float),
        regime=Regime.TREND, reference_price=100.0,
    )
    score, _ = score_candidate(ctx)
    assert score == 0.0


def test_agirliklar_ozellestirilebilir():
    only_volume = ScanWeights(relative_volume=1.0, trend_strength=0.0,
                              volatility=0.0, recent_move=0.0)
    a, _ = score_candidate(_ctx(rel_volume=3.0, adx=5.0), only_volume)
    b, _ = score_candidate(_ctx(rel_volume=0.1, adx=50.0), only_volume)
    assert a > b


# --- Secim ve limit ------------------------------------------------------


def test_ws_limitine_uyulur(scanner, config):
    contexts = {f"S{i}": _ctx(f"S{i}", rel_volume=1.0 + i * 0.01) for i in range(100)}
    candidates = scanner.scan(contexts)
    assert len(candidates) <= config.universe.max_symbols_streamed
    assert len(candidates) <= 40


def test_skor_sirali_secilir(scanner):
    contexts = {
        "DUSUK": _ctx("DUSUK", rel_volume=0.2, adx=5.0),
        "YUKSEK": _ctx("YUKSEK", rel_volume=3.0, adx=45.0),
    }
    candidates = scanner.scan(contexts)
    assert candidates[0].ticker == "YUKSEK"


# --- ACIK POZISYON KURALI (Bolum 7.1) — EN KRITIK ------------------------


def test_acik_pozisyon_listeden_ASLA_dusmez(scanner, config):
    """Bolum 7.1'in sert kurali.

    Bir sembol listeden duserse akisi kesilir, fiyati bayatlar ve
    pozisyon KOR yonetilir.
    """
    limit = config.universe.max_symbols_streamed
    # En dusuk skorlu sembolde acik pozisyon var
    contexts = {f"S{i}": _ctx(f"S{i}", rel_volume=2.0, adx=40.0) for i in range(limit + 20)}
    contexts["ZAYIF"] = _ctx("ZAYIF", rel_volume=0.01, adx=1.0, atr_pct=0.0, ret_5=0.0)

    candidates = scanner.scan(contexts, open_positions={"ZAYIF"})
    tickers = {c.ticker for c in candidates}
    assert "ZAYIF" in tickers, "acik pozisyonlu sembol listeden dustu"


def test_sabitlenmis_sembol_isaretlenir(scanner):
    candidates = scanner.scan({"A": _ctx("A")}, open_positions={"A"})
    assert candidates[0].is_pinned


def test_sifir_skorlu_sabitlenmis_yine_tutulur(scanner):
    """Skoru 0 olsa bile acik pozisyon listede kalir."""
    ctx = _ctx("A", rel_volume=0.0, adx=0.0, atr_pct=0.0, ret_5=0.0)
    assert len(scanner.scan({"A": ctx}, open_positions={"A"})) == 1
    assert len(scanner.scan({"A": ctx})) == 0


def test_sabitlenmisler_limiti_asarsa_hepsi_tutulur(config, caplog):
    """Bir pozisyonu kor yonetmek, limit asmaktan tehlikelidir.
    Durum loglanir cunku WS limiti brokerin SERT kisitidir."""
    import logging

    narrow = config.universe.model_copy(update={"max_symbols_streamed": 3})
    scanner = Scanner(narrow)
    contexts = {f"P{i}": _ctx(f"P{i}") for i in range(5)}

    with caplog.at_level(logging.ERROR):
        candidates = scanner.scan(contexts, open_positions=set(contexts))
    assert len(candidates) == 5
    assert any("WS limitini" in r.message for r in caplog.records)


# --- Islem gorebilirlik filtresi -----------------------------------------


def test_islem_goremeyen_sembol_elenir(scanner):
    """Sinyal uretip emir gonderememek en pahali sessiz hatadir."""
    contexts = {"VAR": _ctx("VAR"), "YOK": _ctx("YOK")}
    candidates = scanner.scan(contexts, tradable={"VAR"})
    assert {c.ticker for c in candidates} == {"VAR"}


def test_acik_pozisyon_islem_gorebilirlik_filtresini_ASAR(scanner):
    """Sembol brokerdan dusse bile pozisyonu yonetebilmek icin akis surmeli."""
    contexts = {"KAPALI": _ctx("KAPALI")}
    candidates = scanner.scan(contexts, tradable=set(), open_positions={"KAPALI"})
    assert len(candidates) == 1


def test_tradable_verilmezse_filtre_uygulanmaz(scanner):
    candidates = scanner.scan({"A": _ctx("A"), "B": _ctx("B")})
    assert len(candidates) == 2


# --- Ozet ----------------------------------------------------------------


def test_ozet_sabitlenmisleri_bildirir(scanner):
    candidates = scanner.scan({"A": _ctx("A")}, open_positions={"A"})
    text = scanner.summary(candidates, scanned=195)
    assert "195" in text and "sabitlenmis" in text


def test_bos_tarama_cokmez(scanner):
    assert scanner.scan({}) == []
    assert "0 aday" in scanner.summary([], 0)
