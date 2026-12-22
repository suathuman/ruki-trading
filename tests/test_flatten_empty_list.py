"""Bos pozisyon listesi 'flatten yapildi' diye kaydedilmez.

Broker bos liste dondurdugunde (gercekten pozisyon yok MU, yoksa API
kesintisi mi?) acil kapatma hicbir sey kapatmaz. Onceden cikis 0 idi ve
control.py bunu "FLATTEN elle calistirildi" diye KRITIK alarma yaziyordu:
operator pozisyonlarin kapandigini sanabilirdi.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"ruki_{name}", ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeBroker:
    def __init__(self, reads: list[list]) -> None:
        self.reads = reads
        self.base_url = "fake"
        self.closed: list[str] = []

    def connect(self) -> None:
        pass

    def get_positions(self) -> list:
        return self.reads.pop(0) if self.reads else []

    def close_position(self, deal_id: str):  # pragma: no cover - bu testlerde cagrilmamali
        self.closed.append(deal_id)
        raise AssertionError("bos listede kapatma denenmemeli")


@pytest.fixture
def flatten(monkeypatch):
    import dotenv

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: False)
    mod = _load("emergency_flatten")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    return mod


def _run(flatten, monkeypatch, broker, *args: str) -> int:
    import src.execution.capital_com as cc

    monkeypatch.setattr(cc, "CapitalComBroker", lambda **kw: broker)
    monkeypatch.setattr(sys, "argv", ["emergency_flatten.py", "--env", "demo", *args])
    return flatten.main()


def test_empty_list_twice_exits_nothing_seen(flatten, monkeypatch, capsys):
    broker = _FakeBroker([[], []])
    assert _run(flatten, monkeypatch, broker, "--confirm") == flatten.EXIT_NOTHING_SEEN
    out = capsys.readouterr().out
    assert "ELLE" in out
    assert broker.reads == []  # iki kez okundu


def test_dry_run_empty_list_also_reports_nothing_seen(flatten, monkeypatch):
    assert _run(flatten, monkeypatch, _FakeBroker([[], []]), "--dry-run") == flatten.EXIT_NOTHING_SEEN


def test_second_read_sees_positions_and_proceeds(flatten, monkeypatch, capsys):
    from types import SimpleNamespace as NS

    pos = NS(ticker="AAPL", direction=NS(value="long"), size=1, entry_price=1.0,
             has_stop=True, stop_price=0.9, broker_deal_id="d1")
    broker = _FakeBroker([[], [pos]])
    assert _run(flatten, monkeypatch, broker, "--dry-run") == 0
    assert "1 acik pozisyon" in capsys.readouterr().out


@pytest.fixture
def control(tmp_path, monkeypatch):
    monkeypatch.setenv("RUKI_CONTROL_STATE", str(tmp_path / "cs.json"))
    return _load("control")


def _alerts(tmp_path) -> list[dict]:
    path = tmp_path / "alerts.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_control_flatten_nothing_seen_is_not_logged_as_done(control, tmp_path, monkeypatch):
    import subprocess

    flat = _load("emergency_flatten")
    monkeypatch.setattr(subprocess, "call", lambda *a, **k: flat.EXIT_NOTHING_SEEN)
    code = control.main(["--flatten", "--yes"])
    assert code == flat.EXIT_NOTHING_SEEN
    msgs = [a["text"] for a in _alerts(tmp_path)]
    assert msgs, "bir alarm yazilmali"
    assert not any("elle calistirildi" in m for m in msgs)
    assert any("gorunmedi" in m for m in msgs)


def test_control_flatten_success_still_logged(control, tmp_path, monkeypatch):
    import subprocess

    monkeypatch.setattr(subprocess, "call", lambda *a, **k: 0)
    assert control.main(["--flatten", "--yes"]) == 0
    assert any("elle calistirildi" in a["text"] for a in _alerts(tmp_path))
