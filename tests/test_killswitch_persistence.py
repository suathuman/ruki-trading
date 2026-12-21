"""Kill switch kalicilik testleri — durum yeniden baslatmada KAYBOLMAZ."""

from __future__ import annotations

import json
import os
from datetime import timedelta

import pytest

from src.risk.killswitch import (
    KillEvent,
    KillReason,
    KillSwitch,
    TriggerSource,
    default_state_path,
)
from src.utils.timeutils import now_utc


@pytest.fixture
def sp(tmp_path):
    return tmp_path / "control_state.json"


def _write(path, **data):
    path.write_text(json.dumps(data))


def _recorder():
    calls: list[KillEvent] = []
    return calls, calls.append


def test_default_path_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("RUKI_CONTROL_STATE", str(tmp_path / "x.json"))
    assert default_state_path() == tmp_path / "x.json"
    monkeypatch.delenv("RUKI_CONTROL_STATE")
    assert default_state_path().parts[-2:] == ("data", "control_state.json")


def test_no_state_path_behaves_as_before():
    ks = KillSwitch()
    ks.sync()  # no-op
    ks.trigger(TriggerSource.MANUAL, KillReason.USER_COMMAND, "x")
    assert ks.is_engaged
    ks.reset("fixed")
    assert not ks.is_engaged


def test_missing_file_not_engaged(sp):
    ks = KillSwitch(state_path=sp)
    assert not ks.is_engaged
    assert not sp.exists()


def test_trigger_persists_before_callback(sp):
    seen = {}

    def cb(ev):
        seen.update(json.loads(sp.read_text()))

    ks = KillSwitch(on_trigger=cb, state_path=sp)
    ks.on_drawdown(0.2, 0.15)
    assert seen["engaged"] is True
    e = seen["event"]
    assert e["source"] == "automatic" and e["reason"] == "drawdown_limit"
    assert e["message"] and e["at"] and e["context"]["limit"] == 0.15
    assert not list(sp.parent.glob("*.tmp"))  # temp dosya kalmadi


def test_restart_restores_engaged_without_callback(sp):
    KillSwitch(state_path=sp).on_feed_lost("ws", 99.0)
    calls, cb = _recorder()
    ks2 = KillSwitch(on_trigger=cb, state_path=sp)
    assert ks2.is_engaged and ks2.blocks_new_positions
    assert ks2.event is not None and ks2.event.reason is KillReason.FEED_LOST
    assert calls == []


def test_corrupt_file_blocks_entries_only(sp):
    sp.write_text("{not json")
    calls, cb = _recorder()
    ks = KillSwitch(on_trigger=cb, state_path=sp)
    assert not ks.is_engaged and ks.blocks_new_positions
    assert calls == []


def test_non_dict_or_bad_type_is_engaged(sp):
    sp.write_text("[1]")
    assert KillSwitch(state_path=sp).blocks_new_positions
    sp.write_text(json.dumps({"engaged": "no"}))
    assert KillSwitch(state_path=sp).blocks_new_positions


def test_unreadable_path_is_engaged(tmp_path):
    d = tmp_path / "dir"
    d.mkdir()  # bir dizin dosya gibi okunamaz
    ks = KillSwitch(state_path=d)
    assert ks.blocks_new_positions and not ks.is_engaged


def test_reset_persists_and_restart_clean(sp):
    ks = KillSwitch(state_path=sp)
    ks.manual("x")
    ks.reset("broker kontrol edildi")
    data = json.loads(sp.read_text())
    assert data["engaged"] is False
    assert data["reset"]["note"] == "broker kontrol edildi" and data["reset"]["at"]
    assert not KillSwitch(state_path=sp).is_engaged


def test_reset_empty_note_rejected_and_state_kept(sp):
    ks = KillSwitch(state_path=sp)
    ks.manual("x")
    with pytest.raises(ValueError):
        ks.reset("  ")
    assert ks.is_engaged and json.loads(sp.read_text())["engaged"] is True


def test_sync_file_engaged_triggers_manual_with_callback(sp):
    calls, cb = _recorder()
    ks = KillSwitch(on_trigger=cb, state_path=sp)
    _write(sp, engaged=True, event={"source": "manual", "reason": "user_command",
                                    "message": "operator", "at": now_utc().isoformat(),
                                    "context": {}})
    ks.sync()
    assert ks.is_engaged and len(calls) == 1
    assert calls[0].source is TriggerSource.MANUAL
    assert calls[0].reason is KillReason.USER_COMMAND
    ks.sync()
    assert len(calls) == 1  # tekrar tetiklenmez


def test_sync_file_cleared_without_reset_note_does_not_reopen(sp):
    ks = KillSwitch(state_path=sp)
    ks.on_drawdown(0.2, 0.15)
    _write(sp, engaged=False)
    ks.sync()
    assert ks.is_engaged
    # dosya kendini onarir: hala devrede yazilir
    assert json.loads(sp.read_text())["engaged"] is True


def test_sync_file_deleted_does_not_reopen(sp):
    ks = KillSwitch(state_path=sp)
    ks.manual("x")
    sp.unlink()
    ks.sync()
    assert ks.is_engaged and json.loads(sp.read_text())["engaged"] is True


def test_sync_stale_reset_older_than_engagement_ignored(sp):
    ks = KillSwitch(state_path=sp)
    ks.manual("x")
    old = (now_utc() - timedelta(hours=1)).isoformat()
    _write(sp, engaged=False, reset={"note": "eski", "at": old})
    ks.sync()
    assert ks.is_engaged


def test_sync_newer_reset_note_reopens(sp):
    ks = KillSwitch(state_path=sp)
    ks.manual("x")
    new = (now_utc() + timedelta(seconds=5)).isoformat()
    _write(sp, engaged=False, reset={"note": "duzeltildi", "at": new})
    ks.sync()
    assert not ks.is_engaged
    assert json.loads(sp.read_text())["reset"]["note"] == "duzeltildi"


def test_sync_reset_with_blank_note_ignored(sp):
    ks = KillSwitch(state_path=sp)
    ks.manual("x")
    new = (now_utc() + timedelta(seconds=5)).isoformat()
    _write(sp, engaged=False, reset={"note": " ", "at": new})
    ks.sync()
    assert ks.is_engaged


def test_sync_corrupt_file_blocks_without_callback(sp):
    calls, cb = _recorder()
    ks = KillSwitch(on_trigger=cb, state_path=sp)
    sp.write_text("garbage")
    ks.sync()
    assert not ks.is_engaged and ks.blocks_new_positions and calls == []


def test_sync_corrupt_file_when_engaged_stays_engaged(sp):
    ks = KillSwitch(state_path=sp)
    ks.manual("x")
    sp.write_text("garbage")
    ks.sync()
    assert ks.is_engaged


def test_operator_pause_from_file_and_resume(sp):
    ks = KillSwitch(state_path=sp)
    _write(sp, engaged=False, operator_paused=True)
    ks.sync()
    assert ks.blocks_new_positions and ks.is_paused
    _write(sp, engaged=False, operator_paused=False)
    ks.sync()
    assert not ks.blocks_new_positions


def test_file_resume_does_not_clear_automatic_pause(sp):
    ks = KillSwitch(state_path=sp)
    ks.pause()  # reconciler
    _write(sp, engaged=False, operator_paused=True)
    ks.sync()
    _write(sp, engaged=False, operator_paused=False)
    ks.sync()
    assert ks.blocks_new_positions  # otomatik duraklatma duruyor
    ks.resume()  # reconciler'in kendi resume'u
    assert not ks.blocks_new_positions


def test_reconciler_resume_does_not_clear_operator_pause(sp):
    ks = KillSwitch(state_path=sp)
    _write(sp, engaged=False, operator_paused=True)
    ks.sync()
    ks.resume()
    assert ks.blocks_new_positions


def test_operator_pause_survives_restart(sp):
    _write(sp, engaged=False, operator_paused=True)
    assert KillSwitch(state_path=sp).blocks_new_positions


def test_persist_failure_does_not_block_callback(tmp_path):
    calls, cb = _recorder()
    bad = tmp_path / "nodir" / "deeper" / "s.json"
    ks = KillSwitch(on_trigger=cb, state_path=bad)
    ks.manual("x")
    assert ks.is_engaged and len(calls) == 1


def test_atomic_write_uses_replace(sp, monkeypatch):
    used = []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: (used.append((a, b)), real(a, b))[1])
    KillSwitch(state_path=sp).manual("x")
    assert used and str(used[0][1]) == str(sp)


def test_pause_and_kill_in_the_same_tick_keeps_the_pause(sp):
    """Loki: --pause ve --killswitch ayni tick'e dusunce trigger'in yazimi
    dosyadaki duraklatmayi siliyordu; sonraki tick'te duraklatma kayboluyordu."""
    ks = KillSwitch(state_path=sp)
    _write(sp, engaged=True, operator_paused=True,
           event={"source": "manual", "reason": "user_command", "message": "x",
                  "at": now_utc().isoformat(), "context": {}})
    ks.sync()
    ks.sync()
    assert ks.is_paused
    assert json.loads(sp.read_text())["operator_paused"] is True


def test_bot_write_never_clobbers_operator_pause_written_by_control(sp):
    """control.py duraklatmayi yazar, bot bir sonraki sync'ten ONCE kendi
    olayini kaydeder (ornegin otomatik tetikleme): duraklatma kaybolmamali."""
    ks = KillSwitch(state_path=sp)
    _write(sp, engaged=False, operator_paused=True)
    ks.on_exception(RuntimeError("boom"))  # sync'ten once persist
    assert json.loads(sp.read_text())["operator_paused"] is True
    ks.sync()
    assert ks.is_paused
