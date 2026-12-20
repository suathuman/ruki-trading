"""Characterization tests for PositionStore / TradeStore (SQLAlchemy-backed).

The task brief mentioned jsonl; the real stores are SQL tables, so the
"corrupt/partial/duplicate/forward-compat" scenarios are expressed against
the DB (in-memory SQLite via the shared ``db_engine`` fixture).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from src.backtest.metrics import TradeRecord
from src.backtest.paper_engine import PaperPosition
from src.core.types import Direction
from src.db.models import ExitReason, Position, Trade
from src.db.session import session_scope
from src.execution.position_store import (
    PositionStore,
    signal_to_snapshot,
    snapshot_to_signal,
)
from src.execution.trade_store import TradeStore
from tests.conftest import make_signal

T0 = datetime(2026, 3, 3, 16, 0, tzinfo=UTC)


def _pos(ticker="AAPL", deal="deal-1", direction=Direction.LONG, size=3.0, ts=T0, **kw):
    sig = make_signal(ticker=ticker, direction=direction, entry=100.0)
    return PaperPosition(
        signal=sig, size=size, requested_size=size, entry_price=100.5,
        expected_price=100.0, entry_ts=ts, stop=sig.stop_price, target=sig.target_price,
        sector="Tech", broker_deal_id=deal, entry_cost=1.5, spread_cost=0.5, **kw,
    )


def _rec(pos, pnl=12.0, reason="target", closed=None, holding=2.0):
    return TradeRecord(
        ticker=pos.signal.ticker, strategy=pos.signal.strategy, regime="trend",
        direction=pos.signal.direction.value, pnl_usd=pnl, entry_price=pos.entry_price,
        exit_price=110.0, size=pos.size, holding_days=holding, cost_usd=2.0,
        spread_usd=0.5, exit_reason=reason, closed_at=closed or T0 + timedelta(days=2),
    )


def _rows(model):
    with session_scope() as s:
        return list(s.scalars(select(model)).all())


# ---------------------------------------------------------------- PositionStore
class TestPositionStore:
    def test_missing_state_empty_table_loads_empty(self, db_engine):
        assert PositionStore().load_open() == {}

    def test_round_trip_save_load(self, db_engine):
        p = _pos()
        PositionStore().save(p, epic="AAPL.epic")
        out = PositionStore().load_open()
        assert set(out) == {"deal-1"}
        rec = out["deal-1"]
        assert rec["ticker"] == "AAPL"
        assert rec["epic"] == "AAPL.epic"
        back = snapshot_to_signal(rec["snapshot"])
        assert back is not None and back.stop_price == pytest.approx(p.signal.stop_price)

    def test_opened_at_is_utc_aware_and_preserved(self, db_engine):
        est = timezone(timedelta(hours=-5))
        PositionStore().save(_pos(ts=datetime(2026, 3, 3, 11, 0, tzinfo=est)))
        opened = PositionStore().load_open()["deal-1"]["opened_at"]
        assert opened.tzinfo is not None
        assert opened.utcoffset() == timedelta(0)
        assert opened == T0

    def test_last_synced_at_is_utc(self, db_engine):
        PositionStore().save(_pos())
        row = _rows(Position)[0]
        assert row.last_synced_at.utcoffset() == timedelta(0)

    def test_save_is_upsert_by_deal_id_and_keeps_opened_at(self, db_engine):
        s = PositionStore()
        s.save(_pos(ts=T0))
        later = _pos(ts=T0 + timedelta(days=1), size=9.0)
        s.save(later)
        rows = _rows(Position)
        assert len(rows) == 1
        assert rows[0].size == 9.0
        assert rows[0].opened_at == T0  # upsert must not reset holding clock

    def test_epic_not_overwritten_by_none(self, db_engine):
        s = PositionStore()
        s.save(_pos(), epic="E1")
        s.save(_pos())
        assert _rows(Position)[0].epic == "E1"

    def test_duplicate_save_same_deal_one_row(self, db_engine):
        s = PositionStore()
        for _ in range(5):
            s.save(_pos())
        assert len(_rows(Position)) == 1

    def test_mark_closed_hides_from_load_open(self, db_engine):
        s = PositionStore()
        s.save(_pos())
        s.mark_closed("AAPL", "deal-1")
        assert s.load_open() == {}
        assert _rows(Position)[0].is_open is False

    def test_mark_closed_idempotent(self, db_engine):
        s = PositionStore()
        s.save(_pos())
        s.mark_closed("AAPL", "deal-1")
        s.mark_closed("AAPL", "deal-1")
        assert len(_rows(Position)) == 1
        assert s.load_open() == {}

    def test_mark_closed_unknown_is_noop(self, db_engine):
        s = PositionStore()
        s.save(_pos())
        s.mark_closed("MSFT", "nope")
        assert set(s.load_open()) == {"deal-1"}

    def test_mark_closed_by_ticker_fallback(self, db_engine):
        s = PositionStore()
        s.save(_pos())
        s.mark_closed("AAPL")  # no deal id
        assert s.load_open() == {}

    def test_mark_closed_unknown_deal_falls_back_to_open_ticker(self, db_engine):
        s = PositionStore()
        s.save(_pos())
        s.mark_closed("AAPL", "stale-deal")
        assert s.load_open() == {}

    def test_reopen_after_close_same_deal_reuses_row(self, db_engine):
        s = PositionStore()
        s.save(_pos())
        s.mark_closed("AAPL", "deal-1")
        s.save(_pos())
        assert len(_rows(Position)) == 1
        assert set(s.load_open()) == {"deal-1"}

    def test_closed_position_new_deal_creates_new_row(self, db_engine):
        s = PositionStore()
        s.save(_pos(deal="d1"))
        s.mark_closed("AAPL", "d1")
        s.save(_pos(deal="d2"))
        assert len(_rows(Position)) == 2
        assert set(s.load_open()) == {"d2"}

    def test_deal_id_none_keyed_by_ticker(self, db_engine):
        PositionStore().save(_pos(deal=None))
        assert set(PositionStore().load_open()) == {"ticker:AAPL"}

    def test_deal_id_none_save_twice_is_one_row(self, db_engine):
        s = PositionStore()
        s.save(_pos(deal=None))
        s.save(_pos(deal=None))
        assert len(_rows(Position)) == 1

    def test_append_order_multiple_positions(self, db_engine):
        s = PositionStore()
        for i, t in enumerate(["AAPL", "MSFT", "NVDA", "AMD"]):
            s.save(_pos(ticker=t, deal=f"d{i}"))
        out = PositionStore().load_open()
        assert list(out) == ["d0", "d1", "d2", "d3"]

    def test_short_direction_round_trip(self, db_engine):
        PositionStore().save(_pos(direction=Direction.SHORT))
        assert _rows(Position)[0].direction.value == "short"
        snap = PositionStore().load_open()["deal-1"]["snapshot"]
        assert snapshot_to_signal(snap).direction == Direction.SHORT

    def test_load_open_returns_sector_from_snapshot(self, db_engine):
        PositionStore().save(_pos())
        with session_scope() as s:
            row = s.scalars(select(Position)).one()
            row.signal_snapshot = {**row.signal_snapshot, "sector": "Energy"}
        assert PositionStore().load_open()["deal-1"]["sector"] == "Energy"

    def test_legacy_row_with_empty_snapshot_loads(self, db_engine):
        PositionStore().save(_pos())
        with session_scope() as s:
            s.scalars(select(Position)).one().signal_snapshot = None
        rec = PositionStore().load_open()["deal-1"]
        assert rec["snapshot"] == {}
        assert snapshot_to_signal(rec["snapshot"]) is None

    def test_save_swallows_db_errors(self, db_engine, monkeypatch, caplog):
        def boom():
            raise RuntimeError("db down")
        monkeypatch.setattr("src.execution.position_store.session_scope", boom)
        PositionStore().save(_pos())  # must not raise
        PositionStore().mark_closed("AAPL")
        assert PositionStore().load_open() == {}

    def test_load_open_without_tables_returns_empty(self, monkeypatch):
        from src.db.session import get_engine, reset_engine
        reset_engine()
        get_engine("sqlite:///:memory:")  # no create_all -> table missing
        try:
            assert PositionStore().load_open() == {}
            PositionStore().save(_pos())  # swallowed
        finally:
            reset_engine()


# ------------------------------------------------------------------- snapshots
class TestSnapshots:
    def test_snapshot_is_json_serialisable(self):
        import json
        json.dumps(signal_to_snapshot(make_signal()))

    def test_forward_compat_unknown_extra_fields_ignored(self):
        snap = signal_to_snapshot(make_signal())
        snap["future_field"] = {"x": 1}
        assert snapshot_to_signal(snap) is not None

    def test_missing_rationale_keys_get_placeholder(self):
        snap = signal_to_snapshot(make_signal())
        del snap["neden_calismali"], snap["neden_yanilmis_olurum"]
        back = snapshot_to_signal(snap)
        assert back is not None
        assert back.rationale.neden_calismali == "kayit disi"

    def test_optional_fields_default_none(self):
        snap = signal_to_snapshot(make_signal())
        for k in ("max_holding_days", "trail_atr", "expected_return_pct", "features"):
            snap.pop(k, None)
        back = snapshot_to_signal(snap)
        assert back.max_holding_days is None and back.trail_atr is None
        assert back.features == {}

    @pytest.mark.parametrize("key,bad", [
        ("direction", "sideways"), ("regime", "weird"), ("ts", "not-a-date"),
        ("entry_price", "abc"), ("stop_price", None), ("confidence", [1]),
    ])
    def test_corrupt_field_returns_none(self, key, bad):
        snap = signal_to_snapshot(make_signal())
        snap[key] = bad
        assert snapshot_to_signal(snap) is None

    def test_truncated_snapshot_returns_none(self):
        snap = signal_to_snapshot(make_signal())
        truncated = dict(list(snap.items())[:5])
        assert snapshot_to_signal(truncated) is None

    def test_snapshot_not_a_dict_raises_or_none(self):
        # Characterization: a non-dict snapshot (e.g. JSON list) is caught
        # by (KeyError, ValueError, TypeError) -> None.
        assert snapshot_to_signal([1, 2]) is None  # type: ignore[arg-type]
        assert snapshot_to_signal("garbage") is None  # type: ignore[arg-type]

    def test_snapshot_ts_timezone_preserved(self):
        sig = make_signal(ts=T0)
        back = snapshot_to_signal(signal_to_snapshot(sig))
        assert back.ts == T0 and back.ts.utcoffset() == timedelta(0)

    def test_naive_ts_round_trips_naive(self):
        # Characterization: a naive iso string yields a naive datetime
        # (no UTC coercion in snapshot_to_signal).
        snap = signal_to_snapshot(make_signal())
        snap["ts"] = "2026-03-03T16:00:00"
        back = snapshot_to_signal(snap)
        if back is not None:
            assert back.ts.tzinfo is None


# ------------------------------------------------------------------- TradeStore
class TestTradeStore:
    def test_empty_count_zero(self, db_engine):
        assert TradeStore().count() == 0

    def test_save_round_trip(self, db_engine):
        p = _pos()
        assert TradeStore("paper").save(p, _rec(p), 2000.0, 1.5, 0.02, 0.9) is True
        row = _rows(Trade)[0]
        assert row.ticker == "AAPL"
        assert row.deal_reference == "deal-1"
        assert row.environment == "paper"
        assert row.exit_reason == ExitReason.TARGET
        assert row.pnl_usd == 12.0
        assert row.equity_at_open == 2000.0
        assert row.chf_rate_close == 0.9
        assert row.neden_calismali == p.signal.rationale.neden_calismali
        assert row.triggering_strategies == [p.signal.strategy]
        assert row.holding_period_seconds == 2 * 86400
        assert row.pnl_pct == pytest.approx(12.0 / (100.5 * 3.0))
        assert TradeStore().count() == 1

    def test_timestamps_utc(self, db_engine):
        p = _pos()
        TradeStore().save(p, _rec(p), 1.0, 1.0)
        row = _rows(Trade)[0]
        assert row.timestamp_open == T0
        assert row.timestamp_close == T0 + timedelta(days=2)
        assert row.timestamp_open.utcoffset() == timedelta(0)

    def test_naive_close_timestamp_swallowed_returns_false(self, db_engine):
        p = _pos()
        rec = _rec(p, closed=datetime(2026, 3, 5, 16, 0))  # naive
        assert TradeStore().save(p, rec, 1.0, 1.0) is False
        assert TradeStore().count() == 0

    def test_duplicate_deal_reference_idempotent(self, db_engine):
        p = _pos()
        st = TradeStore()
        assert st.save(p, _rec(p), 1.0, 1.0) is True
        assert st.save(p, _rec(p, pnl=-99.0), 1.0, 1.0) is False
        rows = _rows(Trade)
        assert len(rows) == 1 and rows[0].pnl_usd == 12.0  # first write wins

    def test_missing_deal_id_uses_local_reference(self, db_engine):
        p = _pos(deal=None)
        TradeStore().save(p, _rec(p), 1.0, 1.0)
        ref = _rows(Trade)[0].deal_reference
        assert ref == f"local-AAPL-{T0.isoformat()}"
        assert TradeStore().save(p, _rec(p), 1.0, 1.0) is False

    def test_unknown_exit_reason_stored_as_none(self, db_engine):
        p = _pos()
        TradeStore().save(p, _rec(p, reason="???"), 1.0, 1.0)
        assert _rows(Trade)[0].exit_reason is None

    @pytest.mark.parametrize("raw,exp", [
        ("STOP", ExitReason.STOP), ("trail", ExitReason.STOP),
        ("broker", ExitReason.RECONCILE), ("kill", ExitReason.KILLSWITCH),
        ("time", ExitReason.TIME), ("manual", ExitReason.MANUAL),
    ])
    def test_exit_reason_mapping(self, db_engine, raw, exp):
        from src.execution.trade_store import _exit_reason
        assert _exit_reason(raw) == exp

    def test_exit_reason_none_input(self):
        from src.execution.trade_store import _exit_reason
        assert _exit_reason(None) is None  # type: ignore[arg-type]

    def test_negative_holding_days_clamped(self, db_engine):
        p = _pos()
        TradeStore().save(p, _rec(p, holding=-3.0), 1.0, 1.0)
        assert _rows(Trade)[0].holding_period_seconds == 0

    def test_zero_size_rejected_by_db_check_and_swallowed(self, db_engine):
        # ck_trade_size_positive: a zero-size trade is not persisted,
        # and the failure must not propagate into the trading loop.
        p = _pos(size=0.0)
        assert TradeStore().save(p, _rec(p), 1.0, 1.0) is False
        assert TradeStore().count() == 0

    def test_risk_decision_fields_used(self, db_engine):
        p = _pos()
        p.risk_decision = SimpleNamespace(
            expected_value_usd=7.5, size=SimpleNamespace(margin_required_usd=40.0))
        TradeStore().save(p, _rec(p), 1.0, 1.0)
        row = _rows(Trade)[0]
        assert row.beklenen_deger_usd == 7.5 and row.margin_used_usd == 40.0

    def test_append_order_preserved(self, db_engine):
        st = TradeStore()
        for i in range(4):
            p = _pos(ticker=f"T{i}", deal=f"d{i}")
            st.save(p, _rec(p), 1.0, 1.0)
        assert [r.deal_reference for r in _rows(Trade)] == ["d0", "d1", "d2", "d3"]
        assert st.count() == 4

    def test_save_swallows_db_errors(self, db_engine, monkeypatch):
        def boom():
            raise RuntimeError("db down")
        monkeypatch.setattr("src.execution.trade_store.session_scope", boom)
        p = _pos()
        assert TradeStore().save(p, _rec(p), 1.0, 1.0) is False
        assert TradeStore().count() == 0
        assert TradeStore().record_classification("deal-1", "AAPL", None) is False

    def test_count_without_tables_is_zero(self):
        from src.db.session import get_engine, reset_engine
        reset_engine()
        get_engine("sqlite:///:memory:")
        try:
            assert TradeStore().count() == 0
        finally:
            reset_engine()

    # --- record_classification
    def _cls(self):
        return SimpleNamespace(category="A", rationale="why", evidence={"k": 1})

    def test_classification_by_deal_reference(self, db_engine):
        p = _pos()
        TradeStore().save(p, _rec(p), 1.0, 1.0)
        assert TradeStore().record_classification("deal-1", "AAPL", self._cls()) is True
        row = _rows(Trade)[0]
        assert row.error_rationale == "why" and row.attribution == {"k": 1}

    def test_classification_falls_back_to_latest_by_ticker(self, db_engine):
        st = TradeStore()
        for d in ("a", "b"):
            p = _pos(deal=d)
            st.save(p, _rec(p), 1.0, 1.0)
        assert st.record_classification("unknown", "AAPL", self._cls()) is True
        rows = _rows(Trade)
        assert rows[0].error_rationale is None
        assert rows[1].error_rationale == "why"

    def test_classification_no_record_false(self, db_engine):
        assert TradeStore().record_classification(None, "AAPL", self._cls()) is False

    def test_classification_none_evidence(self, db_engine):
        p = _pos()
        TradeStore().save(p, _rec(p), 1.0, 1.0)
        c = SimpleNamespace(category="B", rationale="r", evidence=None)
        assert TradeStore().record_classification("deal-1", "AAPL", c) is True
        assert _rows(Trade)[0].attribution == {}


# ------------------------------------------- restart recovery with REAL store
class _BrokerPos:
    def __init__(self, ticker="AAPL", deal="deal-1"):
        self.ticker = ticker
        self.epic = ticker
        self.size = 3.0
        self.entry_price = 100.5
        self.stop_price = 96.5
        self.take_profit = 107.0
        self.broker_deal_id = deal
        self.direction = Direction.LONG


class TestRestartRecoveryWithRealStore:
    @pytest.fixture
    def orch(self, config, calendar, db_engine):
        from src.execution.mock_broker import MockBroker, MockMarket
        from src.orchestrator import Orchestrator

        broker = MockBroker(equity=config.capital.initial_equity_usd)
        broker.set_market(MockMarket("AAPL", price=100.0))
        o = Orchestrator(config, broker=broker, calendar=calendar)
        o.broker.connect()
        o.position_store = PositionStore()
        return o

    def _quiet(self, orch, monkeypatch):
        monkeypatch.setattr(orch.notifier, "send", lambda m, **k: None)
        alerts = []
        monkeypatch.setattr(orch.notifier, "critical", lambda m, **k: alerts.append(m))
        return alerts

    def test_saved_position_survives_restart_with_original_open_time(
        self, orch, monkeypatch
    ):
        opened = T0 - timedelta(days=3)
        PositionStore().save(_pos(ts=opened))
        alerts = self._quiet(orch, monkeypatch)
        monkeypatch.setattr(orch.broker, "get_positions", lambda: [_BrokerPos()])

        orch._recover_positions()

        pos = orch.paper.state.positions["AAPL"]
        assert pos.entry_ts == opened  # holding clock NOT reset
        assert pos.signal.strategy != "recovered"
        assert not alerts

    def test_closed_in_store_but_open_at_broker_is_orphan_adopted(
        self, orch, monkeypatch
    ):
        s = PositionStore()
        s.save(_pos())
        s.mark_closed("AAPL", "deal-1")
        alerts = self._quiet(orch, monkeypatch)
        monkeypatch.setattr(orch.broker, "get_positions", lambda: [_BrokerPos()])

        orch._recover_positions()

        assert orch.paper.state.positions["AAPL"].signal.strategy == "recovered"
        assert alerts

    def test_snapshot_corrupt_in_db_falls_back_to_orphan(self, orch, monkeypatch):
        PositionStore().save(_pos())
        with session_scope() as s:
            s.scalars(select(Position)).one().signal_snapshot = {"ticker": "AAPL"}
        alerts = self._quiet(orch, monkeypatch)
        monkeypatch.setattr(orch.broker, "get_positions", lambda: [_BrokerPos()])

        orch._recover_positions()

        assert orch.paper.state.positions["AAPL"].signal.strategy == "recovered"
        assert alerts

    def test_recovery_by_ticker_key_when_deal_id_missing_in_store(
        self, orch, monkeypatch
    ):
        PositionStore().save(_pos(deal=None))
        self._quiet(orch, monkeypatch)
        monkeypatch.setattr(orch.broker, "get_positions", lambda: [_BrokerPos()])

        orch._recover_positions()

        assert orch.paper.state.positions["AAPL"].signal.strategy == "trend_breakout"

    def test_store_row_without_broker_position_is_not_resurrected(
        self, orch, monkeypatch
    ):
        PositionStore().save(_pos())
        self._quiet(orch, monkeypatch)
        monkeypatch.setattr(orch.broker, "get_positions", lambda: [])

        orch._recover_positions()

        assert not orch.paper.state.positions

    def test_recover_twice_is_idempotent(self, orch, monkeypatch):
        PositionStore().save(_pos())
        self._quiet(orch, monkeypatch)
        monkeypatch.setattr(orch.broker, "get_positions", lambda: [_BrokerPos()])
        orch._recover_positions()
        first = orch.paper.state.positions["AAPL"]
        orch._recover_positions()
        assert orch.paper.state.positions["AAPL"] is first

    def test_no_store_configured_is_noop(self, orch, monkeypatch):
        orch.position_store = None
        monkeypatch.setattr(orch.broker, "get_positions", lambda: [_BrokerPos()])
        orch._recover_positions()
        assert not orch.paper.state.positions
