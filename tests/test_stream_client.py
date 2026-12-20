"""WS tasima katmani — `MarketStream`i gercek sokete baglayan parca.

YAKALANAN GERCEK HATA:
  `stream.py` mesaj mantiginin tamamini iceriyordu ama soketi acan
  hicbir sey yoktu; modul orkestratore hic import edilmemisti. Risk
  motorunun "veri 5 sn'den eskiyse islem yok" kapisi, 300 saniyede bir
  atan TARAMA nabziyla besleniyordu — yani kapi yapisal olarak
  kapaliydi. Canlida 295 reddin 185'i bu gerekcelidir.

Testler gercek soket ACMAZ: `connect_fn` enjekte edilir. Aksi halde
test paketi aga ve Capital.com'un ayakta olmasina bagimli olurdu.
"""

from __future__ import annotations

import json
import threading

import pytest

from src.data.stream import MarketStream
from src.data.stream_client import CapitalStreamClient


class FakeSession:
    cst = "CST123"
    security_token = "TOK456"


class FakeSocket:
    """Kaydeden sahte soket. `recv` sirayla verilen mesajlari doner."""

    def __init__(self, inbox: list[str] | None = None, fail_after: int | None = None) -> None:
        self.sent: list[dict] = []
        self._inbox = list(inbox or [])
        self._fail_after = fail_after
        self._recv_count = 0
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True
        return False

    def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    def recv(self, timeout: float | None = None):  # noqa: ARG002
        self._recv_count += 1
        if self._fail_after is not None and self._recv_count > self._fail_after:
            raise ConnectionError("soket koptu")
        if self._inbox:
            return self._inbox.pop(0)
        raise TimeoutError

    def destinations(self) -> list[str]:
        return [m["destination"] for m in self.sent]

    def epics_for(self, destination: str) -> list[str]:
        return [
            epic
            for m in self.sent
            if m["destination"] == destination
            for epic in m.get("payload", {}).get("epics", [])
        ]


def _client(socket: FakeSocket, stream: MarketStream | None = None) -> tuple[CapitalStreamClient, MarketStream]:
    stream = stream or MarketStream()
    client = CapitalStreamClient(
        stream,
        session_provider=lambda: FakeSession(),
        connect_fn=lambda url: socket,  # noqa: ARG005
    )
    return client, stream


def _quote(epic: str, bid: float = 99.9, ask: float = 100.1) -> str:
    return json.dumps({"destination": "quote", "payload": {"epic": epic, "bid": bid, "ofr": ask}})


# --- Abonelik ------------------------------------------------------------


class TestSubscription:
    def test_subscribes_to_watchlist_on_connect(self):
        socket = FakeSocket()
        client, stream = _client(socket)
        client.set_watchlist(["AAPL", "MSFT"])

        client.start()
        _wait_until(lambda: "marketData.subscribe" in socket.destinations())
        client.stop()

        assert sorted(socket.epics_for("marketData.subscribe")) == ["AAPL", "MSFT"]
        assert stream.state.subscribed == {"AAPL", "MSFT"}

    def test_credentials_travel_with_every_message(self):
        """CST/token her mesajda gider — Capital.com boyle istiyor."""
        socket = FakeSocket()
        client, _ = _client(socket)
        client.set_watchlist(["AAPL"])

        client.start()
        _wait_until(lambda: socket.sent)
        client.stop()

        assert all(m["cst"] == "CST123" for m in socket.sent)
        assert all(m["securityToken"] == "TOK456" for m in socket.sent)

    def test_watchlist_change_sends_delta_not_full_list(self):
        """Degisiklik farkla gonderilir; her taramada 40 abonelik yenilenmez."""
        socket = FakeSocket()
        client, _ = _client(socket)
        client.set_watchlist(["AAPL", "MSFT"])

        client.start()
        _wait_until(lambda: "marketData.subscribe" in socket.destinations())

        client.set_watchlist(["AAPL", "NVDA"])
        _wait_until(lambda: "marketData.unsubscribe" in socket.destinations())
        client.stop()

        assert socket.epics_for("marketData.unsubscribe") == ["MSFT"]
        assert "NVDA" in socket.epics_for("marketData.subscribe")

    def test_pinned_symbol_survives_watchlist_change(self):
        """Acik pozisyonlu sembol listeden DUSMEZ (Bolum 7.1)."""
        socket = FakeSocket()
        client, stream = _client(socket)
        client.set_watchlist(["AAPL", "MSFT"], pinned={"MSFT"})

        client.start()
        _wait_until(lambda: "marketData.subscribe" in socket.destinations())

        client.set_watchlist(["NVDA"], pinned={"MSFT"})
        _wait_until(lambda: "NVDA" in socket.epics_for("marketData.subscribe"))
        client.stop()

        assert "MSFT" not in socket.epics_for("marketData.unsubscribe")
        assert "MSFT" in stream.state.subscribed


# --- Yeniden baglanma ----------------------------------------------------


class TestReconnect:
    def test_resubscribes_after_reconnect(self):
        """Yeni oturumda abonelikler SIFIRDAN kurulur.

        Soket tarafi onceki oturumu hatirlamaz. `SubscriptionManager`
        "zaten aboneyim" diye bos liste donerse, yeniden baglanan akis
        saglikli gorunur ve hic kotasyon almaz.
        """
        first = FakeSocket(fail_after=1)
        second = FakeSocket()
        sockets = iter([first, second])

        stream = MarketStream()
        client = CapitalStreamClient(
            stream,
            session_provider=lambda: FakeSession(),
            connect_fn=lambda url: next(sockets),  # noqa: ARG005
        )
        client.set_watchlist(["AAPL", "MSFT"])

        client.start()
        _wait_until(lambda: "marketData.subscribe" in second.destinations(), timeout=8.0)
        client.stop()

        assert sorted(second.epics_for("marketData.subscribe")) == ["AAPL", "MSFT"]
        assert stream.state.reconnects >= 1

    def test_disconnect_does_not_raise_into_caller(self):
        """Kopma ana donguye SIZMAZ — rutin bir ag hiccup'i kill switch'e gitmemeli."""
        socket = FakeSocket(fail_after=1)
        client, stream = _client(socket)
        client.set_watchlist(["AAPL"])

        client.start()
        _wait_until(lambda: stream.state.reconnects >= 1, timeout=8.0)
        client.stop()  # exception atmadan donmeli

        assert stream.state.connected is False

    def test_clean_stop_is_not_counted_as_a_reconnect(self):
        """Kasitli kapanis kopma sayilmamali.

        Sayilsaydi `reconnects` "ag ne kadar sorunluydu" sorusunu
        cevaplamayi birakirdi: her normal kapanis sayaci artirir ve
        gercek kopmalar rutin gurultunun icinde kaybolurdu.
        """
        socket = FakeSocket()
        client, stream = _client(socket)
        client.set_watchlist(["AAPL"])

        client.start()
        _wait_until(lambda: stream.state.connected)
        client.stop()

        assert stream.state.reconnects == 0
        assert stream.state.connected is False


# --- Kotasyon akisi ------------------------------------------------------


class TestQuoteFlow:
    def test_quotes_reach_the_cache(self):
        socket = FakeSocket(inbox=[_quote("AAPL", 99.0, 101.0)])
        client, stream = _client(socket)
        client.set_watchlist(["AAPL"])

        client.start()
        _wait_until(lambda: stream.cache.get("AAPL") is not None)
        client.stop()

        quote = stream.cache.get("AAPL")
        assert quote.bid == 99.0
        assert quote.ask == 101.0

    def test_malformed_message_does_not_stop_the_stream(self):
        """Tek bozuk paket 40 enstrumanin akisini kesmemeli."""
        socket = FakeSocket(inbox=["{bozuk json", _quote("AAPL")])
        client, stream = _client(socket)
        client.set_watchlist(["AAPL"])

        client.start()
        _wait_until(lambda: stream.cache.get("AAPL") is not None)
        client.stop()

        assert stream.cache.get("AAPL") is not None


# --- Yardimci ------------------------------------------------------------


def _wait_until(predicate, timeout: float = 5.0, interval: float = 0.02) -> None:
    """Arka plan thread'ini beklerken sabit `sleep` kullanmaz.

    Sabit bekleme ya testi yavaslatir ya da yuklu makinede kirilgan
    hale getirir; kosul saglaninca hemen donmek ikisini de cozer.
    """
    deadline = threading.Event()
    waited = 0.0
    while waited < timeout:
        if predicate():
            return
        deadline.wait(interval)
        waited += interval
    pytest.fail(f"kosul {timeout} sn icinde saglanmadi")
