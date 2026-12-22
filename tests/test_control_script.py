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


# --- Okunamayan / bozuk durum dosyasi: operator komutu guvenligi GEVSETMEZ ---

ENGAGED = {"engaged": True, "event": {"x": 1}, "operator_paused": True,
           "rebase_request": {"note": "n", "at": "t"}}


def _write(tmp_path, data) -> Path:
    p = tmp_path / "cs.json"
    p.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
    return p


def _flaky_reads(monkeypatch, fails: int):
    """cs.json'un ilk `fails` okumasi OSError(EIO) verir, sonrakiler calisir."""
    real = Path.read_bytes
    left = {"n": fails}

    def read_bytes(self):
        if self.name == "cs.json" and left["n"] > 0:
            left["n"] -= 1
            raise OSError(5, "Input/output error")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)


@pytest.mark.parametrize("argv", [["--pause"], ["--resume"], ["--reset", "not"]])
def test_unreadable_state_refuses_and_writes_nothing(control, tmp_path, monkeypatch, argv):
    _write(tmp_path, ENGAGED)
    with monkeypatch.context() as m:
        _flaky_reads(m, fails=10)
        assert control.main(argv) == control.EXIT_REFUSED
    assert _state(tmp_path) == ENGAGED


@pytest.mark.parametrize("argv", [["--pause"], ["--reset", "not"]])
def test_transient_error_then_readable_is_not_treated_as_corrupt(control, tmp_path, monkeypatch, argv):
    """Tek okuma: ilk okuma hata verirse komut reddedilir; gecerli dosya yedeklenip silinmez."""
    _write(tmp_path, ENGAGED)
    with monkeypatch.context() as m:
        _flaky_reads(m, fails=1)
        assert control.main(argv) == control.EXIT_REFUSED
    assert _state(tmp_path) == ENGAGED
    assert not list(tmp_path.glob("cs.json.corrupt-*"))


def test_readable_engaged_file_survives_pause(control, tmp_path):
    _write(tmp_path, ENGAGED)
    assert control.main(["--pause"]) == 0
    assert _state(tmp_path)["engaged"] is True
    assert _state(tmp_path)["rebase_request"] == ENGAGED["rebase_request"]


def test_unreadable_state_still_allows_killswitch(control, tmp_path, monkeypatch, capsys):
    _write(tmp_path, ENGAGED)
    with monkeypatch.context() as m:
        _flaky_reads(m, fails=1)
        assert control.main(["--killswitch", "--yes"]) == 0
    assert _state(tmp_path)["engaged"] is True
    assert "kaybolabilir" in capsys.readouterr().err


@pytest.mark.parametrize("raw", [b"garbage", b"\xff\xfe\x00bad", b"[1, 2]", b'{"engaged": "yes"}'])
@pytest.mark.parametrize("argv", [["--pause"], ["--resume"]])
def test_pause_resume_on_corrupt_file_refused_untouched(control, tmp_path, raw, argv):
    _write(tmp_path, raw)
    assert control.main(argv) == control.EXIT_REFUSED
    assert (tmp_path / "cs.json").read_bytes() == raw
    if raw.isascii():  # ikili cop icin KillSwitch davranisi: fix/killswitch-undecodable
        assert KillSwitch(state_path=tmp_path / "cs.json").blocks_new_positions


@pytest.mark.parametrize("raw", [b"garbage", b"\xff\xfe\x00bad"])
@pytest.mark.parametrize("argv", [["--killswitch", "--yes"], ["--reset", "onarildi"]])
def test_corrupt_file_is_backed_up_before_overwrite(control, tmp_path, raw, argv):
    _write(tmp_path, raw)
    assert control.main(argv) == 0
    baks = list(tmp_path.glob("cs.json.corrupt-*"))
    assert len(baks) == 1 and baks[0].read_bytes() == raw
    _state(tmp_path)  # artik gecerli JSON


def test_killswitch_on_binary_garbage_engages(control, tmp_path):
    _write(tmp_path, b"\xff\xfe\x00bad")
    assert control.main(["--killswitch", "--yes"]) == 0
    assert KillSwitch(state_path=tmp_path / "cs.json").is_engaged


def test_reset_refused_when_backup_cannot_be_written(control, tmp_path, monkeypatch):
    _write(tmp_path, b"garbage")
    real = Path.write_bytes

    def no_backup(self, data):
        if ".corrupt-" in self.name:
            raise OSError(28, "No space left on device")
        return real(self, data)

    with monkeypatch.context() as m:
        m.setattr(Path, "write_bytes", no_backup)
        assert control.main(["--reset", "onarildi"]) == control.EXIT_REFUSED
    assert (tmp_path / "cs.json").read_bytes() == b"garbage"


def test_refused_exit_code_differs_from_argparse(control):
    assert control.EXIT_REFUSED not in (0, 1, 2)


# --- _read_state ile bot'un load_state'i AYNI dosyalari gecerli sayar ---
# Kural sapmasi tehlikeli: CLI "ok" dedigi ama bot'un bozuk sayip blokladigi
# bir dosyayi --pause/--resume yeniden yazar ve blogu kaldirirdi.

PARITY_CORPUS = [
    b'{"engaged": true}', b'{"engaged": false, "operator_paused": true}', b"{}",
    b'{"other": 1}', b"[1, 2]", b'"str"', b"1", b"null", b'{"engaged": "true"}',
    b'{"engaged": 1}', b'{"operator_paused": 0}', b'{"operator_paused": null}',
    # main'de load_state ikili copte UnicodeDecodeError kacirir; duzeltmesi
    # fix/killswitch-undecodable dalinda. O dal girince bu xfail (strict) patlar.
    pytest.param(b"\xff\xfe\x00bad", marks=pytest.mark.xfail(
        raises=UnicodeDecodeError, strict=True, reason="fix/killswitch-undecodable")),
    b"", b"   ", b"\n", b'{"engaged": NaN}', b'{"x": NaN}',
    b'\xef\xbb\xbf{"engaged": true}', b"{not json", b'{"engaged": true} trailing',
    b'{"engaged": true, "engaged": "x"}',
    # main'de load_state asiri derin JSON'da RecursionError kacirir; duzeltmesi
    # fix/killswitch-undecodable dalinda. O dal girince bu xfail (strict) patlar.
    pytest.param(b"[" * 100000, id="deep", marks=pytest.mark.xfail(
        raises=RecursionError, strict=True, reason="fix/killswitch-undecodable")),
]


def test_killswitch_on_deeply_nested_file_engages(control, tmp_path):
    _write(tmp_path, b"[" * 100000)
    assert control.main(["--killswitch", "--yes"]) == 0
    assert _state(tmp_path)["engaged"] is True
    assert len(list(tmp_path.glob("cs.json.corrupt-*"))) == 1


@pytest.mark.parametrize("raw", PARITY_CORPUS)
def test_read_state_matches_killswitch_load_state(control, tmp_path, raw):
    from src.risk.killswitch import ControlStateError, load_state

    p = tmp_path / "cs.json"
    p.write_bytes(raw)
    try:
        expected = load_state(p)
        bot_ok = True
    except ControlStateError:
        bot_ok = False
    status, data, _, _ = control._read_state(p)
    assert (status == "ok") == bot_ok, (raw, status)
    if bot_ok:
        assert data == expected


def test_read_state_missing_matches_load_state(control, tmp_path):
    from src.risk.killswitch import load_state

    p = tmp_path / "yok.json"
    assert control._read_state(p)[0] == "missing" and load_state(p) == {}
