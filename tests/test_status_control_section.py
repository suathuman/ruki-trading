"""scripts/status.py: kontrol ve risk durumu bolumu (salt okunur)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def status_mod(monkeypatch):
    # Import aninda .env YUKLENMEMELI (load_dotenv artik main() icinde).
    called = []
    import dotenv

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: called.append(1))
    spec = importlib.util.spec_from_file_location("ruki_status", ROOT / "scripts" / "status.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert called == []
    return mod


def test_no_files(status_mod, capsys):
    status_mod.show_control_state()
    out = capsys.readouterr().out
    assert "Kontrol dosyasi yok" in out
    assert "Risk durumu dosyasi yok" in out


def test_engaged_paused_rebase_and_risk(status_mod, capsys, tmp_path, monkeypatch):
    ctrl = Path(tmp_path / "control.json")
    ctrl.write_text(
        json.dumps(
            {
                "engaged": True,
                "operator_paused": True,
                "event": {
                    "reason": "drawdown",
                    "message": "dd 31%",
                    "at": "2026-12-22T10:00:00+00:00",
                },
                "rebase_request": {"note": "fixed", "at": "2026-12-22T11:00:00+00:00"},
            }
        )
    )
    monkeypatch.setenv("RUKI_CONTROL_STATE", str(ctrl))
    risk = Path(tmp_path / "risk.json")
    risk.write_text(
        json.dumps(
            {
                "equity": 1800.0,
                "peak_equity": 2000.0,
                "realized_pnl_today": 0.0,
                "realized_pnl_week": 0.0,
                "trades_this_week": 0,
                "day_key": None,
                "week_key": None,
            }
        )
    )
    monkeypatch.setenv("RUKI_RISK_STATE", str(risk))
    status_mod.show_control_state()
    out = capsys.readouterr().out
    assert "DEVREDE" in out and "drawdown" in out and "dd 31%" in out
    assert "EVET (operator)" in out
    assert "Tepe sifirlama istegi bekliyor" in out
    assert "dusus %10.0" in out


def test_corrupt_files_reported_not_raised(status_mod, capsys, tmp_path, monkeypatch):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    monkeypatch.setenv("RUKI_CONTROL_STATE", str(bad))
    monkeypatch.setenv("RUKI_RISK_STATE", str(bad))
    status_mod.show_control_state()
    out = capsys.readouterr().out
    assert "Kontrol dosyasi OKUNAMADI" in out
    assert "Risk durumu OKUNAMADI" in out
