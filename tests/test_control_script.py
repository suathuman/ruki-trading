"""scripts/control.py — operator komutlari durum dosyasina ulasir."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from src.risk.killswitch import KillSwitch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "control.py"


@pytest.fixture
def control(tmp_path, monkeypatch):
    monkeypatch.setenv("RUKI_CONTROL_STATE", str(tmp_path / "cs.json"))
    spec = importlib.util.spec_from_file_location("ruki_control", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _state(tmp_path):
    return json.loads((tmp_path / "cs.json").read_text())


def test_killswitch_reaches_running_bot(control, tmp_path, capsys):
    assert control.main(["--killswitch", "--yes"]) == 0
    assert _state(tmp_path)["engaged"] is True
    calls = []
    ks = KillSwitch(on_trigger=calls.append, state_path=tmp_path / "cs.json")
    # bot yeniden baslasa da devrede; calisan bot ise sync ile alir
    assert ks.is_engaged
    out = capsys.readouterr().out
    assert "bir sonraki dongude uygulanir" not in out or "state" in out.lower()


def test_killswitch_triggers_callback_on_running_bot(control, tmp_path):
    calls = []
    ks = KillSwitch(on_trigger=calls.append, state_path=tmp_path / "cs.json")
    control.main(["--killswitch", "--yes"])
    ks.sync()
    assert ks.is_engaged and len(calls) == 1


def test_killswitch_does_not_overwrite_existing_event(control, tmp_path):
    ks = KillSwitch(state_path=tmp_path / "cs.json")
    ks.on_drawdown(0.2, 0.15)
    control.main(["--killswitch", "--yes"])
    assert _state(tmp_path)["event"]["reason"] == "drawdown_limit"


def test_pause_resume(control, tmp_path):
    ks = KillSwitch(state_path=tmp_path / "cs.json")
    control.main(["--pause"])
    ks.sync()
    assert ks.blocks_new_positions
    control.main(["--resume"])
    ks.sync()
    assert not ks.blocks_new_positions


def test_pause_preserves_engaged(control, tmp_path):
    control.main(["--killswitch", "--yes"])
    control.main(["--pause"])
    control.main(["--resume"])
    assert _state(tmp_path)["engaged"] is True


def test_reset_requires_note(control, tmp_path):
    control.main(["--killswitch", "--yes"])
    with pytest.raises(SystemExit):
        control.main(["--reset", "   "])
    assert _state(tmp_path)["engaged"] is True


def test_reset_reopens_running_bot(control, tmp_path):
    ks = KillSwitch(state_path=tmp_path / "cs.json")
    control.main(["--killswitch", "--yes"])
    ks.sync()
    assert ks.is_engaged
    assert control.main(["--reset", "broker kontrol edildi"]) == 0
    assert _state(tmp_path)["engaged"] is False
    ks.sync()
    assert not ks.is_engaged


def test_reset_works_on_corrupt_file(control, tmp_path):
    (tmp_path / "cs.json").write_text("garbage")
    assert control.main(["--reset", "dosya onarildi"]) == 0
    assert not KillSwitch(state_path=tmp_path / "cs.json").is_engaged
