"""Okunamayan kontrol dosyasi pozisyonlari TASFIYE ETMEZ; yalniz yeni giris bloklanir.

Neden: elle JSON duzenlerken bir yazim hatasi ya da tek seferlik okuma hatasi,
eskiden kill switch geri cagrimini (tum emir iptali + tum pozisyonlarin piyasa
emriyle kapatilmasi) calistiriyordu. Tasfiye yalniz dosyada ACIK ve GECERLI
`engaged: true` varsa yapilir.
"""

from __future__ import annotations

import importlib.util
import json
from datetime import timedelta
from pathlib import Path

import pytest

from src.execution.mock_broker import MockBroker, MockMarket
from src.orchestrator import Orchestrator
from src.risk.killswitch import KillSwitch
from src.utils.timeutils import now_utc

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "control.py"


def _control():
    spec = importlib.util.spec_from_file_location("ruki_control_fs", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def sp(tmp_path):
    return tmp_path / "cs.json"


def _recorder():
    calls: list = []
    return calls, calls.append


# ------------------------------------------------------------------ KillSwitch


def test_startup_corrupt_blocks_entries_without_engaging(sp):
    sp.write_text("{not json")
    calls, cb = _recorder()
    ks = KillSwitch(on_trigger=cb, state_path=sp)
    assert not ks.is_engaged and ks.blocks_new_positions and ks.is_paused
    assert ks.fail_safe_reason
    assert calls == []
    assert sp.read_text() == "{not json"


def test_sync_corrupt_blocks_without_liquidation_or_rewrite(sp):
    calls, cb = _recorder()
    ks = KillSwitch(on_trigger=cb, state_path=sp)
    sp.write_text("garbage")
    ks.sync()
    ks.sync()
    assert not ks.is_engaged and ks.blocks_new_positions
    assert calls == []
    assert sp.read_text() == "garbage"
    assert not list(sp.parent.glob("*.corrupt-*"))


def test_corrupt_to_readable_not_engaged_lifts_block(sp):
    ks = KillSwitch(state_path=sp)
    sp.write_text("garbage")
    ks.sync()
    assert ks.blocks_new_positions
    sp.write_text(json.dumps({"engaged": False}))
    ks.sync()
    assert not ks.blocks_new_positions and ks.fail_safe_reason is None


def test_startup_corrupt_then_fixed_lifts_block(sp):
    sp.write_text("garbage")
    ks = KillSwitch(state_path=sp)
    sp.write_text(json.dumps({}))
    ks.sync()
    assert not ks.blocks_new_positions


def test_corrupt_to_readable_engaged_runs_callback_once(sp):
    calls, cb = _recorder()
    ks = KillSwitch(on_trigger=cb, state_path=sp)
    sp.write_text("garbage")
    ks.sync()
    assert calls == []
    sp.write_text(json.dumps({"engaged": True}))
    ks.sync()
    ks.sync()
    assert ks.is_engaged and len(calls) == 1
    assert not ks.fail_safe_reason


def test_wrongly_typed_engaged_is_unreadable_not_a_kill(sp):
    calls, cb = _recorder()
    ks = KillSwitch(on_trigger=cb, state_path=sp)
    sp.write_text(json.dumps({"engaged": "true"}))
    ks.sync()
    assert calls == [] and not ks.is_engaged and ks.blocks_new_positions


def test_real_kill_survives_corrupt_then_readable_without_reset(sp):
    ks = KillSwitch(state_path=sp)
    ks.manual("x")
    sp.write_text("garbage")
    ks.sync()
    assert ks.is_engaged
    sp.write_text(json.dumps({"engaged": False}))
    ks.sync()
    assert ks.is_engaged  # reset notu yok -> gercek kill acilmaz


def test_fail_safe_reason_is_reported_until_cleared(sp):
    ks = KillSwitch(state_path=sp)
    sp.write_text("garbage")
    ks.sync()
    first = ks.fail_safe_reason
    ks.sync()
    assert ks.fail_safe_reason == first


def test_real_trigger_over_corrupt_file_keeps_backup_copy(sp):
    ks = KillSwitch(state_path=sp)
    sp.write_text("garbage")
    ks.on_drawdown(0.3, 0.15)
    assert json.loads(sp.read_text())["engaged"] is True
    backups = list(sp.parent.glob("cs.json.corrupt-*"))
    assert len(backups) == 1 and backups[0].read_text() == "garbage"


def test_programmatic_fail_safe_block_and_clear(sp):
    ks = KillSwitch(state_path=sp)
    ks.fail_safe_block("sync exploded")
    assert ks.blocks_new_positions and not ks.is_engaged
    sp.write_text(json.dumps({"engaged": False}))
    ks.sync()
    assert not ks.blocks_new_positions


# ------------------------------------------------------------------ Orchestrator


class _Notifier:
    def __init__(self):
        self.criticals: list[str] = []

    def critical(self, msg, **kw):  # noqa: ANN001, ARG002
        self.criticals.append(msg)

    def send(self, *a, **k):  # noqa: ANN002, ANN003
        pass

    warning = send


def _orch(config, calendar, path):  # noqa: ANN001
    broker = MockBroker(equity=config.capital.initial_equity_usd)
    broker.set_market(MockMarket("AAPL", price=100.0))
    o = Orchestrator(config, broker=broker, calendar=calendar, control_state_path=path)
    o.broker.connect()
    o.notifier = _Notifier()
    return o


def _spy_close(o):  # noqa: ANN001
    calls: list = []
    o.broker.close_position = lambda *a, **k: calls.append(a)  # type: ignore[method-assign]
    o.broker.cancel_order = lambda *a, **k: calls.append(a)  # type: ignore[method-assign]
    return calls


def test_orchestrator_corrupt_file_does_not_liquidate_and_alerts_once(config, calendar, sp):  # noqa: ANN001
    o = _orch(config, calendar, sp)
    calls = _spy_close(o)
    sp.write_text("{oops")
    o._sync_control_state()
    o._sync_control_state()
    o._sync_control_state()
    assert calls == []
    assert not o.kill.is_engaged and o.kill.blocks_new_positions
    assert len(o.notifier.criticals) == 1
    assert sp.read_text() == "{oops"


def test_orchestrator_sync_exception_blocks_only(config, calendar, sp):  # noqa: ANN001
    o = _orch(config, calendar, sp)
    calls = _spy_close(o)

    def boom():
        raise OSError("disk")

    o.kill.sync = boom  # type: ignore[method-assign]
    o._sync_control_state()
    assert calls == [] and not o.kill.is_engaged and o.kill.blocks_new_positions
    o._sync_control_state()
    assert len(o.notifier.criticals) == 1


def test_orchestrator_recovers_from_sync_exception_when_readable(config, calendar, sp):  # noqa: ANN001
    o = _orch(config, calendar, sp)
    real = o.kill.sync
    state = {"fail": True}

    def flaky():
        if state["fail"]:
            raise OSError("disk")
        real()

    o.kill.sync = flaky  # type: ignore[method-assign]
    o._sync_control_state()
    assert o.kill.blocks_new_positions
    state["fail"] = False
    sp.write_text(json.dumps({"engaged": False}))
    o._sync_control_state()
    assert not o.kill.blocks_new_positions


def test_orchestrator_startup_with_corrupt_file_has_no_broker_actions(config, calendar, sp):  # noqa: ANN001
    sp.write_text("garbage")
    o = _orch(config, calendar, sp)
    calls = _spy_close(o)
    assert not o.kill.is_engaged and o.kill.blocks_new_positions
    o._sync_control_state()
    assert calls == []
    assert len(o.notifier.criticals) == 1  # acilistaki bozukluk ilk senkta bildirilir


def test_orchestrator_explicit_engaged_true_still_liquidates(config, calendar, sp):  # noqa: ANN001
    o = _orch(config, calendar, sp)
    sp.write_text(json.dumps({"engaged": True}))
    o._sync_control_state()
    assert o.kill.is_engaged


# ------------------------------------------------------------------ rebase hygiene


def _dd_orch(config, calendar, tmp_path):  # noqa: ANN001
    cs, rs = tmp_path / "cs.json", tmp_path / "rs.json"
    broker = MockBroker(equity=config.capital.initial_equity_usd)
    broker.set_market(MockMarket("AAPL", price=100.0))
    o = Orchestrator(config, broker=broker, calendar=calendar,
                     control_state_path=cs, risk_state_path=rs)
    o.broker.connect()
    o.notifier = _Notifier()
    o.paper.state.peak_equity = 2000.0
    o.paper.state.equity = 1500.0
    o._persist_risk_state()
    return o, cs, rs


def _state(p):  # noqa: ANN001
    return json.loads(p.read_text())


def test_applied_request_is_consumed_and_recorded(config, calendar, tmp_path, monkeypatch):  # noqa: ANN001
    o, cs, rs = _dd_orch(config, calendar, tmp_path)
    monkeypatch.setenv("RUKI_CONTROL_STATE", str(cs))
    o.kill.on_drawdown(0.25, 0.10)
    _control().main(["--reset", "dd incelendi", "--rebase-peak"])
    o._sync_control_state()
    d = _state(cs)
    assert "rebase_request" not in d
    assert d["rebase_last"]["outcome"] == "applied"
    assert d["engaged"] is False and d["reset"]["note"] == "dd incelendi"  # operatorun alanlari duruyor
    assert o.paper.state.peak_equity == pytest.approx(1500.0)


def test_stale_request_older_than_engagement_is_refused_and_consumed(config, calendar, tmp_path):  # noqa: ANN001
    o, cs, rs = _dd_orch(config, calendar, tmp_path)
    old = (now_utc() - timedelta(hours=1)).isoformat()
    o.kill.on_drawdown(0.25, 0.10)
    d = _state(cs)
    d["rebase_request"] = {"note": "eski", "at": old}
    d["engaged"] = False
    d["reset"] = {"note": "r", "at": (now_utc() + timedelta(seconds=1)).isoformat()}
    cs.write_text(json.dumps(d))
    o._sync_control_state()
    assert not o.kill.is_engaged
    assert o.paper.state.peak_equity == 2000.0  # rebase UYGULANMADI
    d2 = _state(cs)
    assert "rebase_request" not in d2 and d2["rebase_last"]["outcome"] == "refused"
    assert any("eski" in m or "REDDEDILDI" in m for m in o.notifier.criticals)


def test_stale_request_refused_even_while_engaged_but_new_one_waits(config, calendar, tmp_path):  # noqa: ANN001
    o, cs, rs = _dd_orch(config, calendar, tmp_path)
    o.kill.on_drawdown(0.25, 0.10)
    d = _state(cs)
    d["rebase_request"] = {"note": "eski", "at": (now_utc() - timedelta(hours=1)).isoformat()}
    cs.write_text(json.dumps(d))
    o._sync_control_state()
    assert "rebase_request" not in _state(cs)
    d = _state(cs)
    d["rebase_request"] = {"note": "yeni", "at": (now_utc() + timedelta(hours=1)).isoformat()}
    cs.write_text(json.dumps(d))
    o._sync_control_state()
    assert _state(cs)["rebase_request"]["note"] == "yeni"
    assert o.kill.is_engaged


def test_consumption_preserves_operator_fields(config, calendar, tmp_path):  # noqa: ANN001
    o, cs, rs = _dd_orch(config, calendar, tmp_path)
    o.kill.on_drawdown(0.25, 0.10)
    d = _state(cs)
    d["rebase_request"] = {"note": "eski", "at": (now_utc() - timedelta(hours=1)).isoformat()}
    d["operator_paused"] = True
    cs.write_text(json.dumps(d))
    o._sync_control_state()
    d2 = _state(cs)
    assert d2["operator_paused"] is True and d2["engaged"] is True


def test_plain_reset_clears_pending_rebase_request(tmp_path, monkeypatch):
    cs = tmp_path / "cs.json"
    monkeypatch.setenv("RUKI_CONTROL_STATE", str(cs))
    ctl = _control()
    ctl.main(["--reset", "a", "--rebase-peak"])
    assert "rebase_request" in _state(cs)
    ctl.main(["--reset", "b"])
    assert "rebase_request" not in _state(cs)


def test_lost_risk_state_does_not_reapply_consumed_request(config, calendar, tmp_path, monkeypatch):  # noqa: ANN001
    o, cs, rs = _dd_orch(config, calendar, tmp_path)
    monkeypatch.setenv("RUKI_CONTROL_STATE", str(cs))
    o.kill.on_drawdown(0.25, 0.10)
    _control().main(["--reset", "dd", "--rebase-peak"])
    o._sync_control_state()
    rs.unlink()
    o2 = Orchestrator(config, broker=o.broker, calendar=calendar,
                      control_state_path=cs, risk_state_path=rs)
    o2.paper.state.peak_equity = 1900.0
    o2._sync_control_state()
    assert o2.paper.state.peak_equity == 1900.0


def test_lost_risk_state_with_legacy_unconsumed_old_request_is_refused(config, calendar, tmp_path):  # noqa: ANN001
    """Eski surumden kalan, tuketilmemis istek + kayip risk durumu."""
    o, cs, rs = _dd_orch(config, calendar, tmp_path)
    o.kill.on_drawdown(0.25, 0.10)
    d = _state(cs)
    d.update(engaged=False, reset={"note": "r", "at": (now_utc() + timedelta(seconds=1)).isoformat()},
             rebase_request={"note": "n", "at": (now_utc() - timedelta(hours=2)).isoformat()})
    cs.write_text(json.dumps(d))
    rs.unlink()
    o2 = Orchestrator(config, broker=o.broker, calendar=calendar,
                      control_state_path=cs, risk_state_path=rs)
    o2.paper.state.peak_equity = 1900.0
    o2._sync_control_state()
    assert o2.paper.state.peak_equity == 1900.0
    assert "rebase_request" not in _state(cs)
