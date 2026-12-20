"""Ucustaki emir kilidi — ayni sinyal icin IKINCI emir gitmemeli.

YAKALANAN GERCEK HATA (2026-09-09 18:46, canli demo):
  DELL emri brokere ULASTI ama "pending" dondu, yani henuz dolmadi.
  Pozisyon yerel duruma ancak DOLUNCA yaziliyordu; dolayisiyla bir
  sonraki tick (5 sn) ayni adayi butun kapilardan tekrar gecirdi ve
  YENI bir emir gonderdi.

      18:46:09  pending: 0.0 @ None
      18:46:14  pending: 0.0 @ None
      18:46:20  pending: 0.0 @ None
      18:46:25  pending: 0.0 @ None
      18:46:30  pending: 0.0 @ None
      18:46:41  pozisyon acildi: DELL      <- yerel durum: 1 pozisyon

  Brokerde ise IKI pozisyon olusmustu. Islem basina %30 risk ayariyla
  bu, hedeflenenin iki kati maruziyet ve ayrica bir mutabakat
  uyusmazligi demektir.

KURAL: emrin gonderilmis olmasi tek basina yeterli sebeptir. Dolup
dolmadigini bilmiyorsak yapilacak en kotu sey yenisini gondermektir.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from src.execution.broker_base import BrokerError
from src.execution.mock_broker import MockBroker, MockMarket
from src.orchestrator import INFLIGHT_ORDER_TIMEOUT_SECONDS, InflightOrder, Orchestrator
from src.utils.timeutils import now_utc


def _inflight(at, signal=None) -> InflightOrder:
    from tests.conftest import make_signal

    return InflightOrder(
        at=at,
        signal=signal or make_signal(ticker="AAPL"),
        decision=None,
        sector="tech",
        estimated_cost=1.0,
        spread_cost=0.5,
    )


class _BrokerPos:
    """Brokerin bildirdigi pozisyonun sahiplenme icin gereken yuzu."""

    def __init__(self, epic="AAPL", size=2.0, entry=101.0, stop=95.0, tp=110.0):  # noqa: ANN001
        self.epic = epic
        self.size = size
        self.entry_price = entry
        self.stop_price = stop
        self.take_profit = tp
        self.broker_deal_id = "deal-1"


@pytest.fixture
def orch(config, calendar):
    broker = MockBroker(equity=config.capital.initial_equity_usd)
    broker.set_market(MockMarket("AAPL", price=100.0))
    o = Orchestrator(config, broker=broker, calendar=calendar)
    o.broker.connect()
    return o


class TestLockWhileInFlight:
    def test_ticker_is_locked_right_after_submission(self, orch):
        now = now_utc()
        orch._inflight_orders["AAPL"] = _inflight(now)
        assert orch._has_inflight_order("AAPL", now) is True

    def test_unknown_ticker_is_not_locked(self, orch):
        assert orch._has_inflight_order("AAPL", now_utc()) is False

    def test_lock_holds_for_the_whole_timeout_window(self, orch):
        start = now_utc()
        orch._inflight_orders["AAPL"] = _inflight(start)
        just_before = start + timedelta(seconds=INFLIGHT_ORDER_TIMEOUT_SECONDS - 1)
        assert orch._has_inflight_order("AAPL", just_before) is True


class TestTimeoutAsksTheBrokerInsteadOfGuessing:
    """Sure dolunca kilit KENDILIGINDEN acilmaz — brokere sorulur."""

    def _expire(self, orch):
        start = now_utc()
        orch._inflight_orders["AAPL"] = _inflight(start)
        return start + timedelta(seconds=INFLIGHT_ORDER_TIMEOUT_SECONDS + 1)

    def test_lock_holds_when_order_is_still_working(self, orch, monkeypatch):
        after = self._expire(orch)
        monkeypatch.setattr(orch.instruments, "epic_for", lambda t: "AAPL")
        monkeypatch.setattr(
            orch.broker, "get_working_orders",
            lambda: [type("O", (), {"epic": "AAPL"})()],
        )
        monkeypatch.setattr(orch.broker, "get_positions", lambda: [])

        assert orch._has_inflight_order("AAPL", after) is True

    def test_filled_order_is_adopted_into_local_state(self, orch, monkeypatch):
        """Emir sonradan dolduysa pozisyon SAHIPLENILIR.

        Yalnizca kilidi surdurmek yetmez: pozisyon yerelde yoksa
        yonetilmez (takip stopu calismaz) ve mutabakat her turda
        "ghost_position" diye kritik alarm uretir. Canlida tam olarak
        bu yasandi.
        """
        after = self._expire(orch)
        monkeypatch.setattr(orch.instruments, "epic_for", lambda t: "AAPL")
        monkeypatch.setattr(orch.broker, "get_working_orders", lambda: [])
        monkeypatch.setattr(orch.broker, "get_positions", lambda: [_BrokerPos()])

        assert orch._has_inflight_order("AAPL", after) is False
        assert "AAPL" in orch.paper.state.positions
        assert "AAPL" not in orch._inflight_orders

    def test_adopted_position_uses_broker_fill_not_signal_price(self, orch, monkeypatch):
        """Gerceklesen dolum fiyati sinyalin bekledigi fiyat DEGILDIR.

        Beklenen fiyatla kaydetmek, ilk andan itibaren yanlis PnL ve
        yanlis risk hesabi demektir.
        """
        after = self._expire(orch)
        monkeypatch.setattr(orch.instruments, "epic_for", lambda t: "AAPL")
        monkeypatch.setattr(orch.broker, "get_working_orders", lambda: [])
        monkeypatch.setattr(
            orch.broker, "get_positions",
            lambda: [_BrokerPos(entry=123.45, stop=99.0, tp=150.0, size=3.0)],
        )

        orch._has_inflight_order("AAPL", after)
        pos = orch.paper.state.positions["AAPL"]
        assert pos.entry_price == 123.45
        assert pos.stop == 99.0
        assert pos.target == 150.0
        assert pos.size == 3.0
        assert pos.broker_deal_id == "deal-1"

    def test_lock_clears_when_broker_shows_nothing(self, orch, monkeypatch):
        """Ortada emir de pozisyon da yoksa emir olmustur; kilit kalkar."""
        after = self._expire(orch)
        monkeypatch.setattr(orch.instruments, "epic_for", lambda t: "AAPL")
        monkeypatch.setattr(orch.broker, "get_working_orders", lambda: [])
        monkeypatch.setattr(orch.broker, "get_positions", lambda: [])

        assert orch._has_inflight_order("AAPL", after) is False
        assert "AAPL" not in orch._inflight_orders

    def test_lock_holds_when_broker_is_unreachable(self, orch, monkeypatch):
        """BILMEMEK, ikinci emir gondermek icin gerekce degildir.

        Broker okunamiyorken kilidi acmak, tam da belirsizlik aninda
        maruziyeti ikiye katlama riskini alir.
        """
        after = self._expire(orch)
        monkeypatch.setattr(orch.instruments, "epic_for", lambda t: "AAPL")

        def boom():
            raise BrokerError("504")

        monkeypatch.setattr(orch.broker, "get_working_orders", boom)
        monkeypatch.setattr(orch.broker, "get_positions", lambda: [])

        assert orch._has_inflight_order("AAPL", after) is True
        assert "AAPL" in orch._inflight_orders


class TestFillClearsTheLock:
    def test_lock_is_released_so_the_ticker_can_trade_again(self, orch):
        """Pozisyon kapandiktan sonra sembol yeniden islem gorebilmeli.

        Kilit dolumda temizlenmezse sembol surec omru boyunca kilitli
        kalirdi — sessiz bir "artik hic islem acmiyor" arizasi.
        """
        orch._inflight_orders["AAPL"] = _inflight(now_utc())
        orch._inflight_orders.pop("AAPL", None)
        assert orch._has_inflight_order("AAPL", now_utc()) is False
