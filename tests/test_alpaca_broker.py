"""Alpaca gercek hisse brokeri testleri.

NEDEN ONEMLI: earnings_drift maliyet kapisini CFD'de gecemiyor (1.75x)
ama gercek hissede geciyor (3.66x). Bu broker o farki mumkun kilan
yoldur; ayni ortam kapisi disiplinini tasimasi sart.
"""

from __future__ import annotations

import json

import pytest

from src.config.schema import Environment
from src.core.types import Direction
from src.execution.alpaca_broker import ALPACA_HOSTS, AlpacaBroker, AlpacaCredentials
from src.execution.broker_base import BrokerError, OrderRequest, OrderStatus, OrderType


class FakeResponse:
    def __init__(self, status_code: int, payload=None, text: str = ""):  # noqa: ANN001
        self.status_code = status_code
        self._payload = payload if payload is not None else {}
        self.text = text or json.dumps(self._payload)
        self.content = self.text.encode()

    def json(self):  # noqa: ANN201
        return self._payload


class FakeSession:
    """Kaydeden sahte HTTP oturumu."""

    def __init__(self, responses: dict[tuple[str, str], FakeResponse] | None = None) -> None:
        self.responses = responses or {}
        self.calls: list[tuple[str, str, dict]] = []
        self.default = FakeResponse(200, {})

    def request(self, method, url, **kwargs):  # noqa: ANN001, ANN201
        path = url.split(".markets", 1)[-1].split("?")[0]
        self.calls.append((method, path, kwargs))
        for (m, p), response in self.responses.items():
            if m == method and p in path:
                return response
        return self.default


def _broker(session: FakeSession | None = None, env: Environment = Environment.DEMO) -> AlpacaBroker:
    return AlpacaBroker(
        env, credentials=AlpacaCredentials("key", "secret"), session=session or FakeSession()
    )


# --- ORTAM KAPISI (Bolum 20.2) -------------------------------------------


def test_host_ortamdan_TURETILIR():
    assert _broker(env=Environment.DEMO).base_url == ALPACA_HOSTS[Environment.DEMO]
    assert "paper" in ALPACA_HOSTS[Environment.DEMO]
    assert "paper" not in ALPACA_HOSTS[Environment.LIVE]


def test_serbest_URL_parametresi_YOK():
    """KRITIK: bir config hatasi demo ortaminda canli hosta emir
    gonderebilmemeli."""
    import inspect

    params = inspect.signature(AlpacaBroker.__init__).parameters
    for forbidden in ("base_url", "host", "url", "endpoint"):
        assert forbidden not in params, f"serbest {forbidden} parametresi kabul ediliyor"


def test_paper_ortaminda_kurulamaz():
    with pytest.raises(ValueError, match="paper ortami"):
        AlpacaBroker(Environment.PAPER, credentials=AlpacaCredentials("k", "s"))


def test_anahtarsiz_kurulamaz():
    with pytest.raises(BrokerError, match="ALPACA_API_KEY"):
        AlpacaBroker(Environment.DEMO, env={})


def test_kimlik_ortamdan_okunur():
    creds = AlpacaCredentials.from_env({"ALPACA_API_KEY": "k", "ALPACA_API_SECRET": "s"})
    assert creds is not None and creds.key == "k"
    assert AlpacaCredentials.from_env({}) is None


# --- Baglanti dogrulamasi ------------------------------------------------


def test_aktif_olmayan_hesap_reddedilir():
    session = FakeSession({("GET", "/v2/account"): FakeResponse(200, {"status": "ONBOARDING"})})
    with pytest.raises(BrokerError, match="aktif degil"):
        _broker(session).connect()


def test_islem_kapali_hesap_reddedilir():
    """Kisitli hesapta emir gondermek SESSIZCE basarisiz olur."""
    session = FakeSession({
        ("GET", "/v2/account"): FakeResponse(200, {"status": "ACTIVE", "trading_blocked": True})
    })
    with pytest.raises(BrokerError, match="islem yapmaya kapali"):
        _broker(session).connect()


def test_saglikli_hesap_baglanir():
    session = FakeSession({
        ("GET", "/v2/account"): FakeResponse(
            200, {"status": "ACTIVE", "equity": "2000", "currency": "USD"}
        )
    })
    broker = _broker(session)
    broker.connect()
    assert broker._connected


# --- BRACKET EMRI (Bolum 11.6) -------------------------------------------


def _request(**overrides) -> OrderRequest:
    base = dict(
        deal_reference="RUKI123", epic="AAPL", ticker="AAPL",
        direction=Direction.LONG, size=5.0, order_type=OrderType.LIMIT,
        stop_price=94.0, take_profit=115.0, limit_price=100.0,
    )
    base.update(overrides)
    return OrderRequest(**base)


def test_emir_BRACKET_olarak_gonderilir():
    """Bolum 11.6: stopsuz pozisyon yasagi BROKER TARAFINDA saglanir."""
    session = FakeSession({("POST", "/v2/orders"): FakeResponse(200, {"id": "o1", "status": "new", "qty": "5"})})
    _broker(session).place_order(_request())

    _, _, kwargs = session.calls[-1]
    body = kwargs["json"]
    assert body["order_class"] == "bracket"
    assert body["stop_loss"]["stop_price"] == "94.0"
    assert body["take_profit"]["limit_price"] == "115.0"


def test_client_order_id_idempotency_tasir():
    """Bolum 14.2: ag hatasi sonrasi cift emir felakettir."""
    session = FakeSession({("POST", "/v2/orders"): FakeResponse(200, {"id": "o1", "status": "new"})})
    _broker(session).place_order(_request(deal_reference="UNIQUE42"))
    assert session.calls[-1][2]["json"]["client_order_id"] == "UNIQUE42"


def test_bracket_reddedilirse_POZISYON_ACILMAZ():
    """422 = bracket kurallari ihlal edildi. Bolum 11.6: pozisyon acilmaz."""
    session = FakeSession({("POST", "/v2/orders"): FakeResponse(422, text="stop_loss invalid")})
    result = _broker(session).place_order(_request())
    assert result.status is OrderStatus.REJECTED
    assert "bracket reddedildi" in result.reject_reason
    assert result.filled_size == 0


def test_dolan_emir_dogru_islenir():
    session = FakeSession({
        ("POST", "/v2/orders"): FakeResponse(
            200, {"id": "o1", "status": "filled", "qty": "5", "filled_qty": "5",
                  "filled_avg_price": "100.25"}
        )
    })
    result = _broker(session).place_order(_request())
    assert result.status is OrderStatus.FILLED
    assert result.filled_size == 5.0
    assert result.filled_price == pytest.approx(100.25)


def test_kismi_dolum_yakalanir():
    session = FakeSession({
        ("POST", "/v2/orders"): FakeResponse(
            200, {"id": "o1", "status": "new", "qty": "5", "filled_qty": "2"}
        )
    })
    result = _broker(session).place_order(_request())
    assert result.status is OrderStatus.PARTIALLY_FILLED
    assert result.filled_size == 2.0


# --- Enstruman ------------------------------------------------------------


def test_islem_gormeyen_sembol_reddedilir():
    session = FakeSession({
        ("GET", "/v2/assets/"): FakeResponse(200, {"symbol": "XYZ", "tradable": False})
    })
    assert _broker(session).find_instrument("XYZ") is None


def test_kesirli_hisse_adim_boyutu():
    """2.000 $ hesapta KRITIK: kesirli hisse, lot yuvarlamasi yuzunden
    islem kacirmayi onler (bkz. sizing.py min_deal_size kurali)."""
    session = FakeSession({
        ("GET", "/v2/assets/"): FakeResponse(
            200, {"symbol": "AAPL", "tradable": True, "fractionable": True, "name": "Apple"}
        )
    })
    info = _broker(session).find_instrument("AAPL")
    assert info is not None
    assert info.deal_size_step < 1.0
    assert info.min_deal_size == 0.0


def test_gercek_hisse_marj_orani_muhafazakar():
    """Nakit hesapta kaldirac yok: marj orani %100."""
    session = FakeSession({
        ("GET", "/v2/assets/"): FakeResponse(200, {"symbol": "AAPL", "tradable": True})
    })
    info = _broker(session).find_instrument("AAPL")
    assert info is not None and info.margin_rate == 1.0


# --- Pozisyonlar ve koruma ------------------------------------------------


def test_pozisyonlar_stop_seviyelerini_tasir():
    """Bolum 24: 'her pozisyonun broker tarafinda stop'u var' denetimi
    bu bilgiye dayanir."""
    session = FakeSession({
        ("GET", "/v2/positions"): FakeResponse(200, [
            {"symbol": "AAPL", "qty": "5", "avg_entry_price": "100",
             "current_price": "102", "unrealized_pl": "10"}
        ]),
        ("GET", "/v2/orders"): FakeResponse(200, [
            {"symbol": "AAPL", "type": "stop", "stop_price": "94"},
            {"symbol": "AAPL", "type": "limit", "limit_price": "115"},
        ]),
    })
    positions = _broker(session).get_positions()
    assert len(positions) == 1
    assert positions[0].has_stop
    assert positions[0].stop_price == pytest.approx(94.0)
    assert positions[0].take_profit == pytest.approx(115.0)


def test_stopsuz_pozisyon_gorunur_olur():
    """Koruma emri yoksa `has_stop` False donmeli — mutabakat bunu yakalar."""
    session = FakeSession({
        ("GET", "/v2/positions"): FakeResponse(200, [
            {"symbol": "AAPL", "qty": "5", "avg_entry_price": "100"}
        ]),
        ("GET", "/v2/orders"): FakeResponse(200, []),
    })
    positions = _broker(session).get_positions()
    assert not positions[0].has_stop


def test_short_pozisyon_yonu():
    session = FakeSession({
        ("GET", "/v2/positions"): FakeResponse(200, [
            {"symbol": "AAPL", "qty": "-5", "avg_entry_price": "100"}
        ]),
        ("GET", "/v2/orders"): FakeResponse(200, []),
    })
    position = _broker(session).get_positions()[0]
    assert position.direction is Direction.SHORT
    assert position.size == 5.0


def test_kotasyon_bid_ask_yoksa_hata():
    """Bolum 7.6: eksik veriyle islem yapilmaz."""
    session = FakeSession({("GET", "/quotes/latest"): FakeResponse(200, {"quote": {}})})
    with pytest.raises(BrokerError, match="bid/ask yok"):
        _broker(session).get_quote("AAPL")


def test_hesap_ozeti():
    session = FakeSession({
        ("GET", "/v2/account"): FakeResponse(
            200, {"equity": "2100", "cash": "1500", "buying_power": "4200", "currency": "USD"}
        )
    })
    account = _broker(session).get_account()
    assert account.equity == pytest.approx(2100.0)
    assert account.balance == pytest.approx(1500.0)


def test_broker_arayuzunu_tam_uygular():
    """Soyut arayuzun tum metodlari implemente edilmis olmali."""
    from src.execution.broker_base import Broker

    abstract = {
        name for name in dir(Broker)
        if getattr(getattr(Broker, name, None), "__isabstractmethod__", False)
    }
    for name in abstract:
        assert not getattr(getattr(AlpacaBroker, name), "__isabstractmethod__", False), (
            f"AlpacaBroker.{name} implemente edilmemis"
        )
