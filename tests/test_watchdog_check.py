"""scripts/watchdog_check.py — izlenen sistemden BAGIMSIZ nabiz ve alarm denetcisi.

Ders L043/L062 (docs/dersler.yaml): ana dongu takilirsa ya da kritik bir
alarm kimse bakmadan durursa disaridan haber verilmeli. Bu betik brokera
dokunmaz, yalniz dosya okur, gerekirse alarm yazar ve bildirim gonderir.
"""

from __future__ import annotations

import importlib.util
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def wd(tmp_path, monkeypatch):
    monkeypatch.setenv("RUKI_HEARTBEAT", str(tmp_path / "heartbeat"))
    monkeypatch.setenv("RUKI_WATCHDOG_STATE", str(tmp_path / "watchdog_state.json"))
    spec = importlib.util.spec_from_file_location("ruki_watchdog", ROOT / "scripts" / "watchdog_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(mod, "notify", lambda title, body: sent.append((title, body)))
    monkeypatch.setattr(mod, "_sleep", lambda s: None)
    monkeypatch.setattr(mod, "_free_bytes", lambda path: 500 * 2**30)  # bol yer
    mod.SENT = sent
    return mod


def _beat(tmp_path, age_s: float) -> None:
    (tmp_path / "heartbeat").write_text(str(time.time() - age_s))


def _alerts(tmp_path) -> list[dict]:
    p = tmp_path / "alerts.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines() if x.strip()] if p.exists() else []


def _critical(tmp_path, minutes_ago: float, acknowledged: bool = False, text: str = "KILL") -> None:
    ts = (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat()
    row = {"ts": ts, "severity": "critical", "text": text, "source": "test",
           "count": 1, "acknowledged": acknowledged}
    with (tmp_path / "alerts.jsonl").open("a") as fh:
        fh.write(json.dumps(row) + "\n")


def test_fresh_heartbeat_is_ok_and_silent(wd, tmp_path):
    _beat(tmp_path, 10)
    assert wd.main([]) == 0
    assert wd.SENT == [] and _alerts(tmp_path) == []


def test_stale_heartbeat_alerts_and_notifies(wd, tmp_path):
    _beat(tmp_path, 400)
    assert wd.main([]) == 1
    assert any(a["severity"] == "critical" and "NABIZ" in a["text"] for a in _alerts(tmp_path))
    assert len(wd.SENT) == 1 and "NABIZ" in wd.SENT[0][0]


def test_missing_heartbeat_is_stale(wd, tmp_path):
    assert wd.main([]) == 1
    assert len(wd.SENT) == 1


def test_unparseable_heartbeat_falls_back_to_mtime(wd, tmp_path):
    (tmp_path / "heartbeat").write_text("bozuk")
    assert wd.main([]) == 0  # dosya az once yazildi


def test_future_timestamp_is_not_trusted_as_fresh(wd, tmp_path):
    """Saat kaymasi: gelecekteki bir zaman damgasi 'cok taze' sayilmaz."""
    p = tmp_path / "heartbeat"
    p.write_text(str(time.time() + 3600))
    old = time.time() - 900
    import os

    os.utime(p, (old, old))
    assert wd.main([]) == 1


def test_stale_notification_is_rate_limited(wd, tmp_path):
    _beat(tmp_path, 400)
    assert wd.main([]) == 1
    assert wd.main([]) == 1
    assert len(wd.SENT) == 1  # ayni sorun icin yeniden bildirim RENOTIFY suresi dolunca


def test_stale_renotifies_after_interval(wd, tmp_path, monkeypatch):
    _beat(tmp_path, 400)
    wd.main([])
    state = json.loads((tmp_path / "watchdog_state.json").read_text())
    state["heartbeat"] -= wd.RENOTIFY_SECONDS + 1
    (tmp_path / "watchdog_state.json").write_text(json.dumps(state))
    wd.main([])
    assert len(wd.SENT) == 2


def test_old_unacknowledged_critical_is_renotified(wd, tmp_path):
    _beat(tmp_path, 5)
    _critical(tmp_path, minutes_ago=45)
    assert wd.main([]) == 2
    assert len(wd.SENT) == 1 and "KRITIK" in wd.SENT[0][0]


def test_recent_or_acknowledged_critical_is_not_renotified(wd, tmp_path):
    _beat(tmp_path, 5)
    _critical(tmp_path, minutes_ago=5)
    _critical(tmp_path, minutes_ago=90, acknowledged=True, text="eski")
    assert wd.main([]) == 0
    assert wd.SENT == []


def test_recovery_clears_state_so_next_outage_notifies_immediately(wd, tmp_path):
    _beat(tmp_path, 400)
    wd.main([])
    _beat(tmp_path, 1)
    assert wd.main([]) == 0
    _beat(tmp_path, 400)
    wd.main([])
    assert len(wd.SENT) == 2


def test_notifier_failure_never_crashes_the_check(wd, tmp_path, monkeypatch):
    def boom(title, body):
        raise OSError("osascript yok")

    monkeypatch.setattr(wd, "notify", boom)
    _beat(tmp_path, 400)
    assert wd.main([]) == 1


def test_unreadable_alert_log_is_reported_not_crashing(wd, tmp_path, capsys):
    _beat(tmp_path, 5)
    (tmp_path / "alerts.jsonl").write_bytes(b"\xff\xfe garbage\n")
    assert wd.main([]) == 0
    assert wd.SENT == []


def test_notify_uses_osascript_without_shell(wd, monkeypatch):
    calls = []
    import subprocess

    spec = importlib.util.spec_from_file_location("ruki_wd2", ROOT / "scripts" / "watchdog_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append((a, k)))
    mod.notify('baslik "x"', "govde")
    (args,), kwargs = calls[0]
    assert args[0] == "osascript" and kwargs.get("shell") in (None, False)
    assert kwargs.get("timeout")


# --- Loki bulgulari: uyku/uyanma, NaN, gelecek durum, saat dilimsiz ts ---


def _state(tmp_path) -> dict:
    return json.loads((tmp_path / "watchdog_state.json").read_text())


def _set_state(tmp_path, **kv) -> None:
    (tmp_path / "watchdog_state.json").write_text(json.dumps(kv))


def test_first_run_after_wake_does_not_alarm(wd, tmp_path):
    _set_state(tmp_path, last_run=time.time() - 20 * 60)  # 20 dk uyku
    _beat(tmp_path, 20 * 60)
    assert wd.main([]) == 0
    assert wd.SENT == [] and _alerts(tmp_path) == []
    assert wd.main([]) == 1  # sorun surerse sonraki tur yakalar
    assert len(wd.SENT) == 1


def test_stale_heartbeat_is_rechecked_before_alarm(wd, tmp_path, monkeypatch):
    _beat(tmp_path, 400)
    monkeypatch.setattr(wd, "_sleep", lambda s: _beat(tmp_path, 1))  # bot bu arada tick atti
    assert wd.main([]) == 0
    assert wd.SENT == []


def test_nan_heartbeat_is_not_fresh(wd, tmp_path):
    import os

    p = tmp_path / "heartbeat"
    p.write_text("nan")
    old = time.time() - 900
    os.utime(p, (old, old))
    assert wd.main([]) == 1


@pytest.mark.parametrize("bad", [float("inf"), "NaN", time.time() + 10 * 86400])
def test_bad_state_values_do_not_silence(wd, tmp_path, bad):
    (tmp_path / "watchdog_state.json").write_text(json.dumps({"heartbeat": bad}).replace('"NaN"', "NaN"))
    _beat(tmp_path, 400)
    assert wd.main([]) == 1
    assert len(wd.SENT) == 1


def test_naive_alert_timestamp_does_not_crash(wd, tmp_path):
    _beat(tmp_path, 5)
    ts = (datetime.now(UTC) - timedelta(minutes=45)).replace(tzinfo=None).isoformat()
    row = {"ts": ts, "severity": "critical", "text": "eski", "source": "x",
           "count": 1, "acknowledged": False}
    (tmp_path / "alerts.jsonl").write_text(json.dumps(row) + "\n")
    assert wd.main([]) == 2


def test_watchdog_own_alert_is_not_renotified_via_critical_path(wd, tmp_path):
    _beat(tmp_path, 5)
    _critical(tmp_path, minutes_ago=45)
    rows = _alerts(tmp_path)
    rows[0]["source"] = "watchdog"
    (tmp_path / "alerts.jsonl").write_text(json.dumps(rows[0]) + "\n")
    assert wd.main([]) == 0
    assert wd.SENT == []


def test_stale_heartbeat_takes_precedence_over_old_critical(wd, tmp_path):
    _beat(tmp_path, 400)
    _critical(tmp_path, minutes_ago=45)
    assert wd.main([]) == 1
    assert len(wd.SENT) == 2


def test_max_age_flag(wd, tmp_path):
    _beat(tmp_path, 100)
    assert wd.main(["--max-age", "60"]) == 1


# --- L056: disk dolulugu (izleyici tarafi; canli yol degil) ---


def _free(monkeypatch, wd, gb):
    monkeypatch.setattr(wd, "_free_bytes", lambda path: int(gb * 2**30))


def test_critical_low_disk_alerts_and_notifies(wd, tmp_path, monkeypatch):
    _beat(tmp_path, 5)
    _free(monkeypatch, wd, 1.5)
    assert wd.main([]) == 3
    assert len(wd.SENT) == 1 and "DISK DOLUYOR" in wd.SENT[0][0]
    rows = _alerts(tmp_path)
    assert len(rows) == 1 and rows[0]["severity"] == "critical"
    assert rows[0]["text"].startswith("DISK DOLUYOR")


def test_warning_low_disk_notifies_without_ledger_row(wd, tmp_path, monkeypatch):
    _beat(tmp_path, 5)
    _free(monkeypatch, wd, 3)
    assert wd.main([]) == 3
    assert len(wd.SENT) == 1 and "azaliyor" in wd.SENT[0][0]
    assert _alerts(tmp_path) == []


def test_low_disk_is_rate_limited_and_clears(wd, tmp_path, monkeypatch):
    _beat(tmp_path, 5)
    _free(monkeypatch, wd, 1)
    wd.main([])
    wd.main([])
    assert len(wd.SENT) == 1
    _free(monkeypatch, wd, 50)
    assert wd.main([]) == 0
    assert "disk" not in _state(tmp_path)


def test_unreadable_disk_is_not_healthy(wd, tmp_path, monkeypatch):
    _beat(tmp_path, 5)

    def boom(path):
        raise OSError("statvfs yok")

    monkeypatch.setattr(wd, "_free_bytes", boom)
    assert wd.main([]) == 3
    assert len(wd.SENT) == 1 and "OKUNAMADI" in wd.SENT[0][0]
    wd.main([])
    assert len(wd.SENT) == 1  # oran sinirli


def test_thresholds_flags(wd, tmp_path, monkeypatch):
    _beat(tmp_path, 5)
    _free(monkeypatch, wd, 8)
    assert wd.main([]) == 0
    assert wd.main(["--min-free-gb", "10"]) == 3
    assert _alerts(tmp_path) == []
    assert wd.main(["--min-free-gb", "20", "--critical-free-gb", "10"]) == 3


def test_stale_heartbeat_outranks_low_disk_but_disk_still_notified(wd, tmp_path, monkeypatch):
    _beat(tmp_path, 400)
    _free(monkeypatch, wd, 1)
    assert wd.main([]) == 1
    assert {t for t, _ in wd.SENT} == {"Ruki: NABIZ YOK", "Ruki: DISK DOLUYOR"}


def test_checks_smallest_of_project_and_data_disks(wd, tmp_path, monkeypatch):
    _beat(tmp_path, 5)
    seen = []

    def free(path):
        seen.append(Path(path))
        return (1 if Path(path) == tmp_path else 100) * 2**30

    monkeypatch.setattr(wd, "_free_bytes", free)
    monkeypatch.setattr(wd, "_device", lambda p: hash(str(p)))  # iki ayri disk
    assert wd.main([]) == 3
    assert tmp_path in seen and wd.ROOT in seen
    assert str(tmp_path) in wd.SENT[0][1]


def test_missing_data_dir_is_not_measured_on_another_disk(wd, tmp_path, monkeypatch):
    gone = tmp_path / "unplugged" / "heartbeat"
    monkeypatch.setenv("RUKI_HEARTBEAT", str(gone))
    seen = []
    monkeypatch.setattr(wd, "_free_bytes", lambda path: seen.append(Path(path)) or 100 * 2**30)
    wd.main([])
    assert gone.parent not in seen
    assert seen == [wd.ROOT]


def test_warning_does_not_delay_critical_escalation(wd, tmp_path, monkeypatch):
    _beat(tmp_path, 5)
    _free(monkeypatch, wd, 4)
    wd.main([])
    _free(monkeypatch, wd, 1)
    wd.main([])
    assert [t for t, _ in wd.SENT] == ["Ruki: disk azaliyor", "Ruki: DISK DOLUYOR"]
    assert len(_alerts(tmp_path)) == 1


def test_missing_data_dir_is_reported(wd, tmp_path, monkeypatch):
    monkeypatch.setenv("RUKI_HEARTBEAT", str(tmp_path / "unplugged" / "heartbeat"))
    assert wd.main([]) in (1, 3)
    assert any("OKUNAMADI" in t for t, _ in wd.SENT)


def test_same_device_measured_once(wd, tmp_path, monkeypatch):
    _beat(tmp_path, 5)
    seen = []
    monkeypatch.setattr(wd, "_device", lambda p: 1)
    monkeypatch.setattr(wd, "_free_bytes", lambda path: seen.append(path) or 100 * 2**30)
    wd.main([])
    assert len(seen) == 1


def test_free_bytes_reads_real_filesystem(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("wd_real", ROOT / "scripts" / "watchdog_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod._free_bytes(tmp_path) > 0
