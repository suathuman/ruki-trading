"""Dar takip (WebSocket) testleri — Bolum 7.1 KATMAN 2.

Uc sert kisit dogrulanir:
  1. Maksimum 40 enstruman
  2. Acik pozisyonlu sembol listeden ASLA dusmez
  3. Bayat veri (>5 sn) ile islem yapilmaz
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from src.data.stream import MarketStream, QuoteCache, parse_quote
from src.utils.timeutils import UTC
from tests.conftest import MID_SESSION


def _message(epic: str = "AAPL", bid: float = 99.9, ask: float = 100.1, ts=None) -> dict:  # noqa: ANN001
    payload = {"epic": epic, "bid": bid, "ofr": ask}
    if ts is not None:
        payload["timestamp"] = int(ts.timestamp() * 1000)
    return {"destination": "quote", "payload": payload}


# --- Mesaj ayristirma ----------------------------------------------------


def test_kotasyon_ayristirilir():
    quote = parse_quote(_message(ts=MID_SESSION))
    assert quote is not None
    assert quote.ticker == "AAPL"
    assert quote.bid == pytest.approx(99.9)
    assert quote.ask == pytest.approx(100.1)
    assert quote.ts == MID_SESSION


def test_eksik_bid_ask_reddedilir():
    """Kismi kotasyonla islem yapmak, bayat veriyle islem yapmaktan farksiz."""
    assert parse_quote({"payload": {"epic": "AAPL", "bid": 100.0}}) is None
    assert parse_quote({"payload": {"epic": "AAPL", "ofr": 100.0}}) is None
    assert parse_quote({"payload": {"bid": 1, "ofr": 2}}) is None


def test_bozuk_deger_reddedilir():
    assert parse_quote({"payload": {"epic": "A", "bid": "abc", "ofr": 1}}) is None


def test_alternatif_alan_adlari():
    assert parse_quote({"payload": {"epic": "A", "bid": 1.0, "offer": 1.1}}) is not None
    assert parse_quote({"payload": {"epic": "A", "bid": 1.0, "ask": 1.1}}) is not None


# --- Bayat veri (Bolum 7.6) — KRITIK -------------------------------------


def test_bayat_kotasyon_DONDURULMEZ():
    """Bolum 7.6: bayat veri (>5 sn) ile islem yapilmaz.

    `get_fresh` 'muhtemelen hala gecerlidir' demez — eski kotasyonu
    None sayar.
    """
    cache = QuoteCache(max_staleness_seconds=5.0)
    from src.core.types import Quote

    cache.put(Quote("AAPL", 99.9, 100.1, MID_SESSION))

    assert cache.get_fresh("AAPL", MID_SESSION + timedelta(seconds=3)) is not None
    assert cache.get_fresh("AAPL", MID_SESSION + timedelta(seconds=8)) is None
    # Ham `get` yine dondurur — tani icin
    assert cache.get("AAPL") is not None


def test_bayat_semboller_listelenir():
    from src.core.types import Quote

    cache = QuoteCache(max_staleness_seconds=5.0)
    cache.put(Quote("TAZE", 1, 2, MID_SESSION))
    cache.put(Quote("BAYAT", 1, 2, MID_SESSION - timedelta(seconds=30)))
    stale = cache.stale_tickers(MID_SESSION)
    assert stale == ["BAYAT"]


def test_yas_olculebilir():
    from src.core.types import Quote

    cache = QuoteCache()
    cache.put(Quote("AAPL", 1, 2, MID_SESSION))
    assert cache.age_seconds("AAPL", MID_SESSION + timedelta(seconds=7)) == pytest.approx(7.0)
    assert cache.age_seconds("YOK") is None


# --- Abonelik (Bolum 7.1) ------------------------------------------------


def test_40_enstruman_limiti():
    stream = MarketStream()
    stream.set_watchlist([f"E{i}" for i in range(100)])
    assert len(stream.state.subscribed) == 40


def test_acik_pozisyon_listeden_ASLA_dusmez():
    """Bolum 7.1'in sert kurali: sembol duserse akis kesilir, fiyat
    bayatlar ve pozisyon KOR yonetilir."""
    stream = MarketStream()
    stream.set_watchlist(["AAPL"], pinned={"AAPL"})
    # Liste tamamen degisti
    stream.set_watchlist([f"OTHER{i}" for i in range(100)])
    assert "AAPL" in stream.state.subscribed


def test_pozisyon_kapaninca_serbest_birakilir():
    stream = MarketStream()
    stream.set_watchlist(["AAPL"], pinned={"AAPL"})
    stream.release("AAPL")
    stream.set_watchlist([f"OTHER{i}" for i in range(100)])
    assert "AAPL" not in stream.state.subscribed


def test_abonelik_farki_dondurulur():
    stream = MarketStream()
    to_add, to_remove = stream.set_watchlist(["A", "B"])
    assert set(to_add) == {"A", "B"} and not to_remove

    to_add, to_remove = stream.set_watchlist(["B", "C"])
    assert to_add == ["C"] and to_remove == ["A"]


# --- Mesaj isleme --------------------------------------------------------


def test_kotasyon_onbellege_yazilir():
    stream = MarketStream()
    stream.handle_message(_message(ts=MID_SESSION))
    assert stream.cache.get("AAPL") is not None
    assert stream.state.quotes_applied == 1


def test_json_string_kabul_edilir():
    stream = MarketStream()
    assert stream.handle_message(json.dumps(_message(ts=MID_SESSION))) is not None


def test_bozuk_mesaj_AKISI_DURDURMAZ():
    """Tek bozuk paket yuzunden 40 enstrumanin akisini kesmek, hatanin
    kendisinden pahaliya patlar."""
    stream = MarketStream()
    assert stream.handle_message("bu json degil") is None
    assert stream.handle_message({"destination": "quote"}) is None
    # Akis calismaya devam ediyor
    assert stream.handle_message(_message(ts=MID_SESSION)) is not None
    assert stream.state.messages_received == 3
    assert stream.state.quotes_applied == 1


def test_ping_nabzi_tazeler_kotasyon_saymaz():
    stream = MarketStream()
    stream.handle_message({"destination": "ping"})
    assert stream.state.quotes_applied == 0
    assert stream.heartbeat.last_message_at is not None


def test_geri_cagrim_hatasi_akisi_kesmez():
    def bozuk(_quote):  # noqa: ANN001, ANN202
        raise RuntimeError("patladi")

    stream = MarketStream(on_quote=bozuk)
    assert stream.handle_message(_message(ts=MID_SESSION)) is not None


# --- Ping ve saglik ------------------------------------------------------


def test_ping_kadansi_limitin_yarisi():
    """WS oturumu 10 dk; ping 5 dk'da bir — tek kacan ping dusurmemeli."""
    stream = MarketStream()
    assert stream.needs_ping(MID_SESSION)
    stream.mark_ping(MID_SESSION)
    assert not stream.needs_ping(MID_SESSION + timedelta(minutes=4))
    assert stream.needs_ping(MID_SESSION + timedelta(minutes=5, seconds=1))


def test_sessiz_besleme_olu_sayilir():
    """Bolum 11.7: feed kopmasi kill switch tetikleyicisidir."""
    stream = MarketStream(max_staleness_seconds=5.0)
    stream.handle_message(_message(ts=MID_SESSION))
    assert stream.is_alive(MID_SESSION + timedelta(seconds=30))
    assert not stream.is_alive(MID_SESSION + timedelta(minutes=5))


def test_kopma_abonelikleri_KORUR():
    """Yeniden baglaninca ayni liste kurulmali; acik pozisyonlu
    semboller kaybolmamali."""
    stream = MarketStream()
    stream.set_watchlist(["A", "B"], pinned={"A"})
    stream.on_connected()
    stream.on_disconnected("ag hatasi")

    assert not stream.state.connected
    assert stream.state.reconnects == 1
    assert stream.subscriptions.subscribed == {"A", "B"}

    stream.on_connected()
    stream.set_watchlist([f"X{i}" for i in range(50)])
    assert "A" in stream.state.subscribed


def test_kopma_geri_cagrimi():
    reasons = []
    stream = MarketStream(on_disconnect=reasons.append)
    stream.on_disconnected("test")
    assert reasons == ["test"]


def test_durum_ozeti():
    stream = MarketStream()
    stream.set_watchlist(["A"])
    stream.on_connected()
    stream.handle_message(_message("A", ts=MID_SESSION))
    status = stream.status()
    assert status["connected"] and status["subscribed"] == 1
    assert status["quotes"] == 1 and status["limit"] == 40
