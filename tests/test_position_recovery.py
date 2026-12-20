"""Yeniden baslatma kurtarmasi — sistem insan beklememeli.

YAKALANAN GERCEK ARIZA (2026-09-09, uc kez):
  Pozisyonlar yalnizca surec belleginde yasiyordu. Her yeniden baslatma
  sonrasi zincir sabitti:

      surec yeniden baslar -> pozisyonlarini unutur
      -> mutabakat brokerdeki pozisyonu "ghost_position" gorur
      -> kritik alarm -> sistem kendini duraklatir
      -> ELLE flatten + resume gerekir

  Otonom calismasi beklenen bir sistemde en pahali ariza budur: sistem
  "bozuk" degildir, yalnizca DURUR ve kimse fark etmezse gunlerce durur.

KURAL: broker HANGI pozisyonun acik oldugunu soyler (tek dogru kaynak),
depo NEDEN acildigini saklar. Ikisi acilista birlestirilir.
"""

from __future__ import annotations

import pytest

from src.core.types import Direction
from src.execution.position_store import signal_to_snapshot, snapshot_to_signal


class _BrokerPos:
    def __init__(self, ticker="AAPL", deal="deal-7", size=2.0, entry=101.0, stop=95.0, tp=120.0):  # noqa: ANN001
        self.ticker = ticker
        self.epic = ticker
        self.size = size
        self.entry_price = entry
        self.stop_price = stop
        self.take_profit = tp
        self.broker_deal_id = deal
        self.direction = Direction.LONG


class _Store:
    """Bellekte depo — testler gercek veritabanina yazmamali."""

    def __init__(self, rows=None):  # noqa: ANN001
        self.rows = rows or {}
        self.saved = []
        self.closed = []

    def load_open(self):
        return self.rows

    def save(self, position, epic=None):  # noqa: ANN001
        self.saved.append((position.signal.ticker, epic))

    def mark_closed(self, ticker, broker_deal_id=None):  # noqa: ANN001
        self.closed.append(ticker)


class TestSnapshotRoundTrip:
    """Ozet, sinyali YONETILEBILIR halde geri vermeli."""

    def test_round_trip_preserves_the_fields_that_manage_the_position(self):
        from tests.conftest import make_signal

        original = make_signal(ticker="AAPL")
        snap = signal_to_snapshot(original)
        back = snapshot_to_signal(snap)

        assert back is not None
        assert back.ticker == original.ticker
        assert back.stop_price == pytest.approx(original.stop_price)
        assert back.target_price == pytest.approx(original.target_price)
        assert back.confidence == pytest.approx(original.confidence)
        assert back.strategy == original.strategy

    def test_rationale_survives_so_the_journal_stays_ex_ante(self):
        """Gerekce yeniden baslatmada UYDURULMAMALI (Bolum 17.1).

        Yeniden kurulan bir gerekce, sonucu bilen bir gerekce olurdu.
        Saklanan, pozisyon acilmadan ONCE muhurlenmis olandir.
        """
        from tests.conftest import make_signal

        original = make_signal(ticker="AAPL")
        back = snapshot_to_signal(signal_to_snapshot(original))
        assert back.rationale.neden_calismali == original.rationale.neden_calismali
        assert back.rationale.neden_yanilmis_olurum == original.rationale.neden_yanilmis_olurum

    def test_malformed_snapshot_returns_none_instead_of_raising(self):
        """Bozuk kayit acilisi DUSURMEMELI."""
        assert snapshot_to_signal({}) is None
        assert snapshot_to_signal({"ticker": "AAPL"}) is None


class TestRecoveryOnStartup:
    @pytest.fixture
    def orch(self, config, calendar):
        from src.execution.mock_broker import MockBroker, MockMarket
        from src.orchestrator import Orchestrator

        broker = MockBroker(equity=config.capital.initial_equity_usd)
        broker.set_market(MockMarket("AAPL", price=100.0))
        o = Orchestrator(config, broker=broker, calendar=calendar)
        o.broker.connect()
        return o

    def test_broker_position_with_record_is_adopted(self, orch, monkeypatch):
        from tests.conftest import make_signal

        signal = make_signal(ticker="AAPL")
        orch.position_store = _Store({
            "deal-7": {"ticker": "AAPL", "epic": "AAPL",
                       "snapshot": signal_to_snapshot(signal), "opened_at": signal.ts},
        })
        orch.paper.positions_store = orch.position_store
        monkeypatch.setattr(orch.broker, "get_positions", lambda: [_BrokerPos()])

        orch._recover_positions()

        assert "AAPL" in orch.paper.state.positions
        pos = orch.paper.state.positions["AAPL"]
        # Fiyat ve stop BROKERDEN gelir, ozetten degil.
        assert pos.entry_price == 101.0
        assert pos.stop == 95.0
        assert pos.broker_deal_id == "deal-7"

    def test_position_without_record_is_still_adopted(self, orch, monkeypatch):
        """Kayitsiz pozisyon ATLANMAZ — sahiplenilir VE alarm uretilir.

        Atlamak daha temiz gorunur ama sonucu tam olarak kacinmaya
        calistigimiz durumdur: pozisyon sahipsiz kalir, mutabakat onu
        her turda ghost gorur, sistem duraklar ve insan bekler.
        """
        orch.position_store = _Store({})
        orch.paper.positions_store = orch.position_store
        monkeypatch.setattr(orch.broker, "get_positions", lambda: [_BrokerPos()])
        alerts = []
        monkeypatch.setattr(orch.notifier, "critical", lambda m, **k: alerts.append(m))
        monkeypatch.setattr(orch.notifier, "send", lambda m, **k: None)

        orch._recover_positions()

        assert "AAPL" in orch.paper.state.positions, "kayitsiz pozisyon sahiplenilmedi"
        assert alerts, "kayitsiz pozisyon icin kritik alarm uretilmedi"
        assert "yerel kaydi yok" in alerts[0]

    def test_recovered_rationale_is_labelled_not_fabricated(self, orch, monkeypatch):
        """Kayip gerekce UYDURULMAMALI (Bolum 17.1).

        Sahte bir gerekce yazmak, sonucu bilen bir gerekce yazmaktir ve
        islem defterini denetlenemez hale getirir. Metin, gerekcenin
        KAYIP oldugunu soylemeli.
        """
        orch.position_store = _Store({})
        orch.paper.positions_store = orch.position_store
        monkeypatch.setattr(orch.broker, "get_positions", lambda: [_BrokerPos()])
        monkeypatch.setattr(orch.notifier, "critical", lambda m, **k: None)
        monkeypatch.setattr(orch.notifier, "send", lambda m, **k: None)

        orch._recover_positions()

        pos = orch.paper.state.positions["AAPL"]
        assert "GEREKCE KAYIP" in pos.signal.rationale.neden_calismali
        assert pos.signal.strategy == "recovered"
        # Bilinmeyen sure penceresi UYDURULMAZ.
        assert pos.signal.max_holding_days is None

    def test_no_broker_positions_is_a_quiet_no_op(self, orch, monkeypatch):
        """Temiz acilis gurultu URETMEMELI."""
        orch.position_store = _Store({})
        monkeypatch.setattr(orch.broker, "get_positions", lambda: [])
        sent = []
        monkeypatch.setattr(orch.notifier, "send", lambda m, **k: sent.append(m))

        orch._recover_positions()

        assert not sent
        assert not orch.paper.state.positions

    def test_broker_unreachable_does_not_crash_startup(self, orch, monkeypatch):
        """Acilista broker okunamazsa surec AYAKTA kalmali.

        Cokmek, launchd dongusune girmek demektir; sistem hicbir sey
        raporlamadan surekli yeniden baslar.
        """
        orch.position_store = _Store({})

        def boom():
            raise ConnectionError("504")

        monkeypatch.setattr(orch.broker, "get_positions", boom)
        orch._recover_positions()  # exception atmamali

    def test_already_known_position_is_not_adopted_twice(self, orch, monkeypatch):
        from tests.conftest import make_signal

        signal = make_signal(ticker="AAPL")
        orch.position_store = _Store({
            "deal-7": {"ticker": "AAPL", "epic": "AAPL",
                       "snapshot": signal_to_snapshot(signal), "opened_at": signal.ts},
        })
        orch.paper.positions_store = orch.position_store
        monkeypatch.setattr(orch.broker, "get_positions", lambda: [_BrokerPos()])

        orch._recover_positions()
        first = orch.paper.state.positions["AAPL"]
        orch._recover_positions()

        assert orch.paper.state.positions["AAPL"] is first
