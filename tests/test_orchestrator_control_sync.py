"""Orkestrator <-> kalici kontrol durumu entegrasyonu."""

from __future__ import annotations

import json

from src.execution.mock_broker import MockBroker, MockMarket
from src.orchestrator import Orchestrator


def _orch(config, calendar, path=None):  # noqa: ANN001
    broker = MockBroker(equity=config.capital.initial_equity_usd)
    broker.set_market(MockMarket("AAPL", price=100.0))
    return Orchestrator(config, broker=broker, calendar=calendar, control_state_path=path)


def test_default_has_no_persistence(config, calendar, tmp_path):  # noqa: ANN001
    o = _orch(config, calendar)
    o.kill.manual("x")
    assert not (tmp_path / "control_state.json").exists()


def test_sync_failure_blocks_entries_without_kill(config, calendar):  # noqa: ANN001
    o = _orch(config, calendar)

    def boom():
        raise OSError("disk")

    o.kill.sync = boom  # type: ignore[method-assign]
    o._sync_control_state()  # tick'i dusurmez
    assert o.kill.blocks_new_positions and not o.kill.is_engaged


def test_file_kill_closes_positions_via_on_kill(config, calendar, tmp_path):  # noqa: ANN001
    p = tmp_path / "cs.json"
    o = _orch(config, calendar, p)
    p.write_text(json.dumps({"engaged": True}))
    o._sync_control_state()
    assert o.kill.is_engaged
    assert json.loads(p.read_text())["engaged"] is True


def test_restart_restores_engaged_without_broker_actions(config, calendar, tmp_path):  # noqa: ANN001
    p = tmp_path / "cs.json"
    _orch(config, calendar, p).kill.manual("x")
    o2 = _orch(config, calendar, p)
    assert o2.kill.is_engaged


def test_restored_kill_notice_names_unmanaged_open_positions(config, calendar, tmp_path):  # noqa: ANN001
    """Loki: devrede geri yuklenen bot pozisyonlari YONETMEZ (tick erken doner);
    operator hangi pozisyonlarin sahipsiz kaldigini bildirimde gormeli."""
    from tests.conftest import make_signal
    from tests.test_late_fill_accounting import _broker_pos

    p = tmp_path / "cs.json"
    _orch(config, calendar, p).kill.manual("x")
    o = _orch(config, calendar, p)
    o.paper.adopt_position(signal=make_signal(ticker="AAPL"), broker_position=_broker_pos())
    msg = o._restored_kill_notice()
    assert "AAPL" in msg and "--reset" in msg


def test_restored_kill_notice_without_positions(config, calendar, tmp_path):  # noqa: ANN001
    p = tmp_path / "cs.json"
    _orch(config, calendar, p).kill.manual("x")
    msg = _orch(config, calendar, p)._restored_kill_notice()
    assert "--reset" in msg and "YONETILMIYOR" not in msg
