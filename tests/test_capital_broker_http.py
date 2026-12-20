"""CapitalComBroker HTTP davranis testleri (sahte oturum, GERCEK AG YOK).

Gercek parayla calisan yollar: oturum acma/yenileme, emir govdesi,
onay eslemesi, kapatma, pozisyon ayristirma. Bir `FakeHTTP` nesnesi
`requests.Session` yerine enjekte edilir; hicbir istek ag'a cikmaz.
"""

from __future__ import annotations

import json as jsonlib
from datetime import timedelta

import pytest

from src.config.schema import Environment
from src.core.types import Direction
from src.execution.broker_base import (
    BrokerError,
    OrderRequest,
    OrderStatus,
    OrderType,
)
from src.execution.capital_com import CapitalComBroker
from src.execution.rate_limit import CapitalRateLimits, SlidingWindowLimiter
from src.utils.timeutils import now_utc


class FakeResp:
    def __init__(self, status=200, body=None, headers=None, text=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self.text = text if text is not None else (jsonlib.dumps(body) if body is not None else "")
        self.content = self.text.encode()

    def json(self):
        return self._body


class FakeHTTP:
    """Yol bazli kuyruk: (METHOD, path-suffix) -> yanit listesi. Son yanit tekrarlanir."""

    def __init__(self):
        self.routes: dict[tuple[str, str], list] = {}
        self.calls: list[dict] = []

    def add(self, method, path, *resps):
        self.routes[(method, path)] = list(resps)

    def _dispatch(self, method, url, **kw):
        self.calls.append({"method": method, "url": url, **kw})
        for (m, p), queue in self.routes.items():
            if m == method and url.endswith(p):
                item = queue.pop(0) if len(queue) > 1 else queue[0]
                if isinstance(item, Exception):
                    raise item
                return item
        raise AssertionError(f"beklenmeyen istek {method} {url}")

    def post(self, url, **kw):
        return self._dispatch("POST", url, **kw)

    def request(self, method, url, **kw):
        return self._dispatch(method, url, **kw)

    def calls_to(self, method, suffix):
        return [c for c in self.calls if c["method"] == method and c["url"].endswith(suffix)]


def _login_ok(cst="C1", tok="T1", account="ACC1"):
    return FakeResp(
        200,
        {"currentAccountId": account, "accountInfo": {"currency": "EUR"}},
        {"CST": cst, "X-SECURITY-TOKEN": tok},
    )


class _NoLimit:
    def acquire(self, *a, **k):
        return 0.0


def _limits(hourly_capacity=1000):
    lim = CapitalRateLimits.default(is_demo=True)
    lim.general = _NoLimit()
    lim.position = _NoLimit()
    lim.session_gate = _NoLimit()
    lim.demo_position_hourly = SlidingWindowLimiter(hourly_capacity, 3600.0, "t")
    return lim


def _broker(http=None, **kw):
    http = http or FakeHTTP()
    if ("POST", "/api/v1/session") not in http.routes:
        http.add("POST", "/api/v1/session", _login_ok())
    b = CapitalComBroker(
        Environment.DEMO, "KEY", "ident", "pw", session=http, limits=_limits(**kw)
    )
    return b, http


def _req(direction=Direction.LONG, order_type=OrderType.MARKET, size=2.0, limit=None):
    return OrderRequest(
        deal_reference="ref-1", epic="AAPL.US", ticker="AAPL", direction=direction,
        size=size, order_type=order_type, stop_price=95.0, take_profit=110.0,
        limit_price=limit,
    )


# --- Oturum ---------------------------------------------------------------


def test_login_payload_ve_session_alanlari():
    b, http = _broker()
    b.connect()
    call = http.calls_to("POST", "/api/v1/session")[0]
    assert call["json"] == {"identifier": "ident", "password": "pw"}
    assert call["headers"]["X-CAP-API-KEY"] == "KEY"
    assert call["url"].startswith(b.base_url) and "demo" in call["url"]
    s = b.session
    assert (s.cst, s.security_token, s.account_id, s.currency) == ("C1", "T1", "ACC1", "EUR")


def test_login_basarisiz_http_hata_firlatir():
    http = FakeHTTP()
    http.add("POST", "/api/v1/session", FakeResp(401, text='{"errorCode":"error.invalid.details"}'))
    b, _ = _broker(http)
    with pytest.raises(BrokerError, match="kimlik/sifre"):
        b.connect()
    assert b.session is None


def test_login_invalid_api_key_mesaji():
    http = FakeHTTP()
    http.add("POST", "/api/v1/session", FakeResp(401, text="error.invalid.api.key"))
    b, _ = _broker(http)
    with pytest.raises(BrokerError, match="DEMO sunucusunda TANINMIYOR"):
        b.connect()


def test_login_429_hiz_siniri_mesaji():
    http = FakeHTTP()
    http.add("POST", "/api/v1/session", FakeResp(429, text="too many"))
    b, _ = _broker(http)
    with pytest.raises(BrokerError, match="Hiz limiti"):
        b.connect()


def test_login_token_basligi_eksikse_hata():
    http = FakeHTTP()
    http.add("POST", "/api/v1/session", FakeResp(200, {}, {"CST": "only-cst"}))
    b, _ = _broker(http)
    with pytest.raises(BrokerError, match="CST / X-SECURITY-TOKEN"):
        b.connect()


def test_login_govdesiz_200_yine_de_oturum_acar():
    http = FakeHTTP()
    http.add("POST", "/api/v1/session", FakeResp(200, None, {"CST": "c", "X-SECURITY-TOKEN": "t"}, text=""))
    b, _ = _broker(http)
    b.connect()
    assert b.session.account_id is None and b.session.currency is None


def test_taze_oturum_yeniden_kullanilir_login_tekrarlanmaz():
    b, http = _broker()
    http.add("GET", "/api/v1/accounts", FakeResp(200, {"accounts": []}))
    b.connect()
    b.keepalive()
    b.keepalive()
    assert len(http.calls_to("POST", "/api/v1/session")) == 1


def test_eskiyen_oturum_proaktif_yenilenir():
    http = FakeHTTP()
    http.add("POST", "/api/v1/session", _login_ok("C1", "T1"), _login_ok("C2", "T2"))
    http.add("GET", "/api/v1/accounts", FakeResp(200, {"accounts": []}))
    b, _ = _broker(http)
    b.connect()
    b.session.last_used_at = now_utc() - timedelta(minutes=9)
    assert b.keepalive() is True
    assert len(http.calls_to("POST", "/api/v1/session")) == 2
    # yenilenen jetonlar istekte kullanildi
    hdr = http.calls_to("GET", "/api/v1/accounts")[-1]["headers"]
    assert hdr["CST"] == "C2" and hdr["X-SECURITY-TOKEN"] == "T2"


def test_401_uzerine_bir_kez_yeniden_oturum_ve_tekrar():
    http = FakeHTTP()
    http.add("POST", "/api/v1/session", _login_ok("C1", "T1"), _login_ok("C2", "T2"))
    http.add("GET", "/api/v1/positions", FakeResp(401, text="expired"), FakeResp(200, {"positions": []}))
    b, _ = _broker(http)
    assert b.get_positions() == []
    assert len(http.calls_to("POST", "/api/v1/session")) == 2
    gets = http.calls_to("GET", "/api/v1/positions")
    assert len(gets) == 2
    assert gets[1]["headers"]["CST"] == "C2"


def test_403_da_yeniden_oturum_tetikler():
    http = FakeHTTP()
    http.add("POST", "/api/v1/session", _login_ok("C1", "T1"), _login_ok("C2", "T2"))
    http.add("GET", "/api/v1/positions", FakeResp(403), FakeResp(200, {"positions": []}))
    b, _ = _broker(http)
    b.get_positions()
    assert len(http.calls_to("POST", "/api/v1/session")) == 2


def test_kalici_401_sonsuz_donguye_girmez():
    http = FakeHTTP()
    http.add("POST", "/api/v1/session", _login_ok())
    http.add("GET", "/api/v1/positions", FakeResp(401, text="x"))
    b, _ = _broker(http)
    with pytest.raises(BrokerError, match="401"):
        b.get_positions()
    assert len(http.calls_to("GET", "/api/v1/positions")) == 2


def test_429_istek_yolunda_yeniden_denenmez_hata_olarak_yuzer():
    http = FakeHTTP()
    http.add("GET", "/api/v1/positions", FakeResp(429, text="rate"))
    b, _ = _broker(http)
    with pytest.raises(BrokerError, match="429"):
        b.get_positions()
    assert len(http.calls_to("GET", "/api/v1/positions")) == 1


def test_oturum_bitisi_401_sonrasi_yenileme_basarisizsa_hata_yayilir():
    http = FakeHTTP()
    http.add("POST", "/api/v1/session", _login_ok(), FakeResp(500, text="boom"))
    http.add("GET", "/api/v1/positions", FakeResp(401))
    b, _ = _broker(http)
    with pytest.raises(BrokerError, match="oturum acilamadi"):
        b.get_positions()


def test_keepalive_basarisiz_ve_istisnada_false():
    http = FakeHTTP()
    http.add("GET", "/api/v1/accounts", FakeResp(500))
    b, _ = _broker(http)
    assert b.keepalive() is False
    http.add("GET", "/api/v1/accounts", TimeoutError("t"))
    assert b.keepalive() is False


def test_disconnect_oturumu_kapatir_ve_hata_yutar():
    http = FakeHTTP()
    http.add("DELETE", "/api/v1/session", FakeResp(200))
    b, _ = _broker(http)
    b.disconnect()  # oturum yok: istek yok
    assert not http.calls_to("DELETE", "/api/v1/session")
    b.connect()
    b.disconnect()
    assert b.session is None
    assert len(http.calls_to("DELETE", "/api/v1/session")) == 1
    b.connect()
    http.add("DELETE", "/api/v1/session", ConnectionError("x"))
    b.disconnect()
    assert b.session is None


def test_stream_session_gecerli_oturum_doner():
    b, _ = _broker()
    assert b.stream_session().cst == "C1"


# --- place_order ----------------------------------------------------------


def _place(b, http, confirm, request=None, post=None):
    http.add("POST", "/api/v1/positions", post or FakeResp(200, {"dealReference": "o_123"}))
    if confirm is not None:
        http.add("GET", "/api/v1/confirms/o_123", confirm)
    return b.place_order(request or _req())


def test_place_order_long_govdesi():
    b, http = _broker()
    res = _place(b, http, FakeResp(200, {"dealStatus": "ACCEPTED", "size": 2.0, "level": 100.5,
                                         "dealId": "ORDER", "affectedDeals": [{"dealId": "POS", "status": "OPENED"}]}))
    body = http.calls_to("POST", "/api/v1/positions")[0]["json"]
    assert body == {
        "epic": "AAPL.US", "direction": "BUY", "size": 2.0, "guaranteedStop": False,
        "stopLevel": 95.0, "profitLevel": 110.0,
    }
    assert res.status is OrderStatus.FILLED
    assert res.broker_deal_id == "POS"  # emir id'si DEGIL, pozisyon id'si
    assert res.filled_price == 100.5 and res.filled_size == 2.0
    assert res.deal_reference == "ref-1"


def test_place_order_short_sell_ve_limit_seviyesi():
    b, http = _broker()
    _place(b, http, FakeResp(200, {"dealStatus": "ACCEPTED", "size": 2.0}),
           _req(Direction.SHORT, OrderType.LIMIT, limit=101.0))
    body = http.calls_to("POST", "/api/v1/positions")[0]["json"]
    assert body["direction"] == "SELL" and body["level"] == 101.0


def test_place_order_market_emrinde_level_yok_marketable_limitte_var():
    b, http = _broker()
    _place(b, http, FakeResp(200, {"dealStatus": "ACCEPTED", "size": 2.0}))
    assert "level" not in http.calls_to("POST", "/api/v1/positions")[0]["json"]
    _place(b, http, FakeResp(200, {"dealStatus": "ACCEPTED", "size": 2.0}),
           _req(order_type=OrderType.MARKETABLE_LIMIT, limit=99.0))
    assert http.calls_to("POST", "/api/v1/positions")[1]["json"]["level"] == 99.0


@pytest.mark.parametrize("code", [200, 201])
def test_place_order_201_de_kabul(code):
    b, http = _broker()
    res = _place(b, http, FakeResp(200, {"dealStatus": "ACCEPTED", "size": 2.0}),
                 post=FakeResp(code, {"dealReference": "o_123"}))
    assert res.status is OrderStatus.FILLED


# KASITLI DEGISIKLIK: 5xx/408 artik REJECTED degil PENDING (sonuc bilinmiyor);
# bkz. tests/test_unknown_order_outcome.py.
@pytest.mark.parametrize("code", [400, 401, 404, 429])
def test_place_order_http_hatasi_rejected(code):
    b, http = _broker()
    http.add("GET", "/api/v1/confirms/x", FakeResp(200, {}))
    res = _place(b, http, None, post=FakeResp(code, text="nope" * 100))
    # 401 yeniden oturum + ikinci deneme de 401 -> yine REJECTED
    assert res.status is OrderStatus.REJECTED
    assert f"HTTP {code}" in res.reject_reason
    assert len(res.reject_reason) <= len(f"HTTP {code}: ") + 200
    assert res.raw == {"status_code": code}
    assert not http.calls_to("GET", "/api/v1/confirms/o_123")


def test_place_order_zaman_asimi_pending_doner():
    """KASITLI DEGISIKLIK (eskiden istisna yayiliyordu): POST zaman asiminda emir
    brokere ulasmis olabilir; sonuc BILINMIYOR => PENDING, cagiran ucustaki kilidi kurar."""
    b, http = _broker()
    res = _place(b, http, None, post=TimeoutError("read timeout"))
    assert res.status is OrderStatus.PENDING


def test_place_order_saatlik_limit_dolunca_istek_gonderilmez():
    b, http = _broker(hourly_capacity=1)
    _place(b, http, FakeResp(200, {"dealStatus": "ACCEPTED", "size": 2.0}))
    res = b.place_order(_req())
    assert res.status is OrderStatus.REJECTED
    assert "saatlik" in res.reject_reason
    assert len(http.calls_to("POST", "/api/v1/positions")) == 1


def test_place_order_dealreference_yoksa_pending():
    b, http = _broker()
    res = _place(b, http, None, post=FakeResp(200, {}))
    assert res.status is OrderStatus.PENDING
    assert res.broker_deal_id is None


def test_place_order_govdesiz_200_pending():
    b, http = _broker()
    res = _place(b, http, None, post=FakeResp(200, None))
    assert res.status is OrderStatus.PENDING


def test_place_order_onay_rejected():
    b, http = _broker()
    res = _place(b, http, FakeResp(200, {"dealStatus": "REJECTED", "reason": "INSUFFICIENT_FUNDS", "dealId": "D"}))
    assert res.status is OrderStatus.REJECTED
    assert res.reject_reason == "INSUFFICIENT_FUNDS"
    assert res.filled_price is None


def test_place_order_onay_endpoint_hata_pending_ve_ref_korunur():
    b, http = _broker()
    res = _place(b, http, FakeResp(500))
    assert res.status is OrderStatus.PENDING
    assert res.broker_deal_id == "o_123"  # sonradan mutabakat icin


def test_place_order_onayda_level_yoksa_fiyat_none():
    b, http = _broker()
    res = _place(b, http, FakeResp(200, {"dealStatus": "ACCEPTED", "size": 2.0}))
    assert res.status is OrderStatus.FILLED
    assert res.filled_price is None


def test_place_order_kismi_dolum():
    b, http = _broker()
    res = _place(b, http, FakeResp(200, {"dealStatus": "ACCEPTED", "size": 1.0, "level": 10}))
    assert res.status is OrderStatus.PARTIALLY_FILLED
    assert res.filled_size == 1.0


def test_place_order_opened_durumu_ve_bilinmeyen_durum():
    b, http = _broker()
    res = _place(b, http, FakeResp(200, {"dealStatus": "OPENED", "size": 2.0}))
    assert res.status is OrderStatus.FILLED
    res = _place(b, http, FakeResp(200, {"dealStatus": "WEIRD", "size": 2.0}))
    assert res.status is OrderStatus.PENDING


def test_confirm_deal_non200_bos_dict():
    b, http = _broker()
    http.add("GET", "/api/v1/confirms/r", FakeResp(404))
    assert b.confirm_deal("r") == {}
    http.add("GET", "/api/v1/confirms/r", FakeResp(200, None))
    assert b.confirm_deal("r") == {}


def test_affected_deals_secimi():
    from src.execution.capital_com import _position_deal_id

    assert _position_deal_id({"dealId": "O"}) == "O"
    assert _position_deal_id({"dealId": "O", "affectedDeals": []}) == "O"
    assert _position_deal_id({"dealId": "O", "affectedDeals": [
        {"dealId": "A", "status": "AMENDED"}, {"dealId": "B", "status": "opened"}]}) == "B"
    assert _position_deal_id({"dealId": "O", "affectedDeals": [{"dealId": "A", "status": "X"}]}) == "A"
    assert _position_deal_id({"dealId": "O", "affectedDeals": ["junk"]}) == "O"
    assert _position_deal_id({}) is None


# --- close_position / update_stop ----------------------------------------


def test_close_position_basarili_filled():
    b, http = _broker()
    http.add("DELETE", "/api/v1/positions/POS", FakeResp(200, {"dealReference": "c_1"}))
    http.add("GET", "/api/v1/confirms/c_1", FakeResp(200, {"dealStatus": "ACCEPTED", "size": 2.0, "level": 105.25}))
    res = b.close_position("POS")
    assert res.status is OrderStatus.FILLED
    assert res.broker_deal_id == "POS" and res.deal_reference == "c_1"
    assert res.filled_size == 2.0 and res.filled_price == 105.25
    assert http.calls_to("DELETE", "/api/v1/positions/POS")[0]["json"] is None


def test_close_position_kismi_boyut_govdede():
    b, http = _broker()
    http.add("DELETE", "/api/v1/positions/POS", FakeResp(200, {"dealReference": "c_1"}))
    http.add("GET", "/api/v1/confirms/c_1", FakeResp(500))
    res = b.close_position("POS", size=0.5)
    assert http.calls_to("DELETE", "/api/v1/positions/POS")[0]["json"] == {"size": 0.5}
    assert res.filled_size == 0.5 and res.filled_price is None
    assert res.status is OrderStatus.PENDING  # onay yok -> bilinmiyor


@pytest.mark.parametrize("code", [400, 404, 429, 500])
def test_close_position_hata_rejected_nedenli(code):
    b, http = _broker()
    http.add("DELETE", "/api/v1/positions/POS", FakeResp(code, text="reason-text"))
    res = b.close_position("POS")
    assert res.status is OrderStatus.REJECTED
    assert f"HTTP {code}" in res.reject_reason and "reason-text" in res.reject_reason
    assert res.deal_reference == "POS"


def test_close_position_referanssiz_yanit_deal_id_ref_olur():
    b, http = _broker()
    http.add("DELETE", "/api/v1/positions/POS", FakeResp(200, {}))
    http.add("GET", "/api/v1/confirms/POS", FakeResp(200, {"dealStatus": "ACCEPTED", "size": 1, "level": 3}))
    res = b.close_position("POS")
    assert res.deal_reference == "POS" and res.status is OrderStatus.FILLED


@pytest.mark.parametrize("confirm", [
    FakeResp(500),                                  # onay alinamadi
    FakeResp(200, {"size": 1, "level": 3}),         # dealStatus yok
    FakeResp(200, {"dealStatus": "WEIRD"}),         # taninmayan durum
])
def test_close_position_belirsiz_onay_pending_olur(confirm):
    """KASITLI DEGISIKLIK: bos/eksik onay eskiden FILLED sayiliyordu."""
    b, http = _broker()
    http.add("DELETE", "/api/v1/positions/POS", FakeResp(200, {"dealReference": "c_1"}))
    http.add("GET", "/api/v1/confirms/c_1", confirm)
    assert b.close_position("POS").status is OrderStatus.PENDING


@pytest.mark.parametrize("status", ["ACCEPTED", "DELETED", "deleted"])
def test_close_position_kabul_durumlari_filled(status):
    b, http = _broker()
    http.add("DELETE", "/api/v1/positions/POS", FakeResp(200, {"dealReference": "c_1"}))
    http.add("GET", "/api/v1/confirms/c_1", FakeResp(200, {"dealStatus": status, "level": 3}))
    assert b.close_position("POS").status is OrderStatus.FILLED


def test_close_position_onay_rejected_ise_filled_denmemeli():
    b, http = _broker()
    http.add("DELETE", "/api/v1/positions/POS", FakeResp(200, {"dealReference": "c_1"}))
    http.add("GET", "/api/v1/confirms/c_1", FakeResp(200, {"dealStatus": "REJECTED", "reason": "MARKET_CLOSED"}))
    res = b.close_position("POS")
    assert res.status is OrderStatus.REJECTED
    assert "MARKET_CLOSED" in (res.reject_reason or "")


def test_update_stop_govde_ve_sonuc():
    b, http = _broker()
    http.add("PUT", "/api/v1/positions/POS", FakeResp(200, {}))
    assert b.update_stop("POS", 97.123456) is True
    assert http.calls_to("PUT", "/api/v1/positions/POS")[0]["json"] == {"stopLevel": 97.1235}
    http.add("PUT", "/api/v1/positions/POS", FakeResp(400, text="bad"))
    assert b.update_stop("POS", 97.0) is False


# --- get_positions --------------------------------------------------------


def test_get_positions_alan_eslemesi():
    b, http = _broker()
    http.add("GET", "/api/v1/positions", FakeResp(200, {"positions": [
        {"position": {"dealId": "D1", "direction": "BUY", "size": 3, "level": 50.5,
                      "stopLevel": 45, "profitLevel": 60, "upl": -1.5},
         "market": {"epic": "AAPL.US", "bid": 51.0}},
        {"position": {"dealId": "D2", "direction": "sell", "size": 1, "level": 10},
         "market": {"epic": "TSLA"}},
    ]}))
    p1, p2 = b.get_positions()
    assert (p1.broker_deal_id, p1.epic, p1.ticker, p1.direction) == ("D1", "AAPL.US", "AAPL", Direction.LONG)
    assert (p1.size, p1.entry_price, p1.stop_price, p1.take_profit) == (3.0, 50.5, 45.0, 60.0)
    assert (p1.current_price, p1.unrealized_pnl) == (51.0, -1.5)
    assert p2.direction is Direction.SHORT and p2.ticker == "TSLA"
    assert p2.stop_price is None and p2.take_profit is None
    assert p2.current_price is None and p2.unrealized_pnl is None


@pytest.mark.parametrize("body", [{"positions": []}, {"positions": None}, {}, None])
def test_get_positions_bos(body):
    b, http = _broker()
    http.add("GET", "/api/v1/positions", FakeResp(200, body))
    assert b.get_positions() == []


def test_get_positions_http_hatasi_istisna():
    b, http = _broker()
    http.add("GET", "/api/v1/positions", FakeResp(500))
    with pytest.raises(BrokerError, match="500"):
        b.get_positions()


def test_get_positions_deal_id_siz_giris_atlanir(caplog):
    """KASITLI DEGISIKLIK (eski karakterizasyon: bos deal id ile donerdi).

    Deal id'siz giris uyarili atlanir; aksi halde mutabakat/kapatma/kill
    switch '' uzerinde islem yapmaya calisirdi.
    """
    b, http = _broker()
    http.add("GET", "/api/v1/positions", FakeResp(200, {"positions": [
        {},
        {"position": {"dealId": "", "size": 1}, "market": {"epic": "BAD"}},
        {"position": {"dealId": "OK", "size": 1}, "market": {"epic": "AAPL.US"}},
    ]}))
    with caplog.at_level("WARNING"):
        out = b.get_positions()
    assert [p.broker_deal_id for p in out] == ["OK"]
    assert "deal id" in caplog.text
    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert errors, "yonetilemeyen maruziyet ERROR olarak loglanmali"
    assert any("BAD" in e.getMessage() and "size=1" in e.getMessage() for e in errors)


def test_get_positions_sayisal_olmayan_boyut_istisna():
    b, http = _broker()
    http.add("GET", "/api/v1/positions", FakeResp(200, {"positions": [
        {"position": {"dealId": "D", "size": "abc"}, "market": {"epic": "X"}}]}))
    with pytest.raises(ValueError):
        b.get_positions()


# --- Enstruman / kotasyon / hesap ----------------------------------------


def _markets(*items):
    return FakeResp(200, {"markets": list(items)})


def test_find_instrument_eslesme_detay_ve_onbellek():
    b, http = _broker()
    http.add("GET", "/api/v1/markets", _markets(
        {"epic": "AAPLX.US", "instrumentType": "SHARES"},
        {"epic": "AAPL.US", "instrumentType": "SHARES", "instrumentName": "Apple",
         "marketStatus": "CLOSED"}))
    http.add("GET", "/api/v1/markets/AAPL.US", FakeResp(200, {
        "instrument": {"marginFactor": 20, "marginFactorUnit": "PERCENTAGE", "currency": "USD"},
        "dealingRules": {"minDealSize": {"value": 0.1}, "minSizeIncrement": {"value": 0.1},
                         "maxDealSize": {"value": 500}, "trailingStopsPreference": "AVAILABLE"},
    }))
    info = b.find_instrument("AAPL")
    assert info.epic == "AAPL.US" and info.name == "Apple"
    assert info.margin_rate == pytest.approx(0.2)
    assert (info.min_deal_size, info.deal_size_step, info.max_deal_size) == (0.1, 0.1, 500.0)
    assert info.broker_trailing_stop is True and info.details_loaded is True
    assert info.is_tradable is True and info.market_status == "CLOSED"
    assert http.calls_to("GET", "/api/v1/markets")[0]["params"] == {"searchTerm": "AAPL"}
    assert b.find_instrument("AAPL") is info
    assert len(http.calls_to("GET", "/api/v1/markets")) == 1


def test_find_instrument_eslesme_yok_none():
    b, http = _broker()
    http.add("GET", "/api/v1/markets", _markets(
        {"epic": "AAPL.US", "instrumentType": "CURRENCIES"},
        {"epic": ""},
        {"epic": "MSFT.US", "instrumentType": "SHARES"}))
    assert b.find_instrument("AAPL") is None


def test_find_instrument_arama_hatasi_none():
    b, http = _broker()
    http.add("GET", "/api/v1/markets", FakeResp(500))
    assert b.find_instrument("AAPL") is None


def test_find_instrument_askiya_alinmis_islem_disi():
    b, http = _broker()
    http.add("GET", "/api/v1/markets", _markets(
        {"epic": "BRK.B", "instrumentType": "SHARES", "marketStatus": "SUSPENDED"}))
    http.add("GET", "/api/v1/markets/BRK.B", FakeResp(500))
    info = b.find_instrument("BRK-B")  # tire -> nokta
    assert info.is_tradable is False
    assert info.details_loaded is False  # detay yoksa varsayilan oldugu bilinir
    assert info.min_deal_size == 1.0  # varsayilan


def test_find_instrument_arama_sonucu_marj_birimi():
    b, http = _broker()
    http.add("GET", "/api/v1/markets", _markets(
        {"epic": "X.US", "marginFactor": 5, "marginFactorUnit": "PERCENTAGE"}))
    http.add("GET", "/api/v1/markets/X.US", FakeResp(200, {"instrument": {"marginFactor": "bad"}}))
    info = b.find_instrument("X")
    assert info.margin_rate == pytest.approx(0.05)  # bozuk detay: arama degeri korunur
    assert info.details_loaded is True


def test_get_quote_ok_ve_hatalar():
    b, http = _broker()
    http.add("GET", "/api/v1/markets/E1", FakeResp(200, {"snapshot": {"bid": 1.0, "offer": 1.1}}))
    q = b.get_quote("E1")
    assert (q.bid, q.ask) == (1.0, 1.1)
    http.add("GET", "/api/v1/markets/E2", FakeResp(200, {"snapshot": {"bid": 1.0}}))
    with pytest.raises(BrokerError, match="bid/ask yok"):
        b.get_quote("E2")
    http.add("GET", "/api/v1/markets/E3", FakeResp(404))
    with pytest.raises(BrokerError, match="404"):
        b.get_quote("E3")


def test_get_account_esleme_ve_hatalar():
    b, http = _broker()
    http.add("GET", "/api/v1/accounts", FakeResp(200, {"accounts": [
        {"accountId": "OTHER", "currency": "USD", "balance": {"balance": 1}},
        {"accountId": "ACC1", "currency": "EUR",
         "balance": {"balance": 1000, "profitLoss": -50, "available": 800, "deposit": 150}},
    ]}))
    b.connect()
    acc = b.get_account()
    assert (acc.equity, acc.available_margin, acc.used_margin) == (950.0, 800.0, 150.0)
    assert acc.currency == "EUR" and acc.balance == 1000.0
    http.add("GET", "/api/v1/accounts", FakeResp(200, {"accounts": []}))
    with pytest.raises(BrokerError, match="bos"):
        b.get_account()
    http.add("GET", "/api/v1/accounts", FakeResp(500))
    with pytest.raises(BrokerError, match="500"):
        b.get_account()


def test_working_orders_cancel_leverage_closed_trade():
    b, http = _broker()
    http.add("GET", "/api/v1/workingorders", FakeResp(200, {"workingOrders": [
        {"workingOrderData": {"dealId": "W1", "direction": "SELL", "orderSize": 2, "orderLevel": 12.5},
         "marketData": {"epic": "E"}}, {}]}))
    w1, w2 = b.get_working_orders()
    assert (w1.broker_order_id, w1.direction, w1.size, w1.limit_price) == ("W1", Direction.SHORT, 2.0, 12.5)
    assert w2.limit_price is None
    http.add("GET", "/api/v1/workingorders", FakeResp(500))
    with pytest.raises(BrokerError):
        b.get_working_orders()
    http.add("DELETE", "/api/v1/workingorders/W1", FakeResp(200))
    assert b.cancel_order("W1") is True
    http.add("DELETE", "/api/v1/workingorders/W1", FakeResp(404))
    assert b.cancel_order("W1") is False

    http.add("GET", "/api/v1/history/transactions", FakeResp(200, {"transactions": [
        {"dealId": "X", "transactionType": "DEPOSIT", "size": "1"},
        {"dealId": "P", "transactionType": "trade", "size": "12.5", "currency": "EUR", "dateUtc": "d"},
    ]}))
    ct = b.get_closed_trade("P")
    assert ct.pnl_account_ccy == 12.5 and ct.currency == "EUR" and ct.closed_at == "d"
    assert b.get_closed_trade("X") is None
    assert b.get_closed_trade("missing") is None
    http.add("GET", "/api/v1/history/transactions", FakeResp(200, {"transactions": [
        {"dealId": "P", "transactionType": "TRADE", "size": "n/a"}]}))
    assert b.get_closed_trade("P") is None
    http.add("GET", "/api/v1/history/transactions", FakeResp(500))
    assert b.get_closed_trade("P") is None
    http.add("GET", "/api/v1/history/transactions", TimeoutError("t"))
    assert b.get_closed_trade("P") is None
