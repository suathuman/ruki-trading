"""Yeniden baslatma provasi: launchd KeepAlive altinda gercek dongunun ozeti.

Demo config + MockBroker + IKI durum dosyasi (main()'in gecirdigi gibi
`default_state_path()` / `default_risk_state_path()`). Senaryo:

  zararla kapanis -> risk_state.json (cevrilmis ozkaynak) -> drawdown kill ->
  YENIDEN BASLAT (devrede, ozkaynak/tepe geri, broker eylemi YOK) -> tick (hala devrede)
  -> `control.py --reset NOT --rebase-peak` -> tick (acik, tepe = defter ozkaynagi)
  -> YENIDEN BASLAT (hala acik, rebase tekrarlanmaz).

Acilista istisna firlatmak KeepAlive altinda cokme dongusudur; bu yuzden
insa adimi ayrica dogrulanir.
"""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

import src.backtest.paper_engine as pe_mod
import src.orchestrator as orch_mod
from src.config.loader import load_config
from src.execution.fx_bridge import FxBridge
from src.execution.mock_broker import MockBroker, MockMarket
from src.orchestrator import Orchestrator
from src.risk.killswitch import default_state_path
from src.risk.state_store import default_path as default_risk_state_path
from tests.conftest import MID_SESSION
from tests.test_orchestrator_characterization import _open

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "control.py"
# Borsa KAPALI (cumartesi): _tick hesap sagligi + kontrol senkronunu calistirir,
# tarama/islem kolu calismaz.
CLOSED = datetime(2026, 3, 7, 12, 0, tzinfo=UTC)
RATE = 1.15  # 1 hesap birimi (CHF) = 1.15 USD


class _Quote:
    def __init__(self, rate):  # noqa: ANN001
        self.rate = rate


class _Provider:
    def get(self, when, base, quote):  # noqa: ANN001, ARG002
        return _Quote(RATE)


@pytest.fixture
def paths(tmp_path, monkeypatch):
    cs, rs = tmp_path / "state" / "control_state.json", tmp_path / "state" / "risk_state.json"
    monkeypatch.setenv("RUKI_CONTROL_STATE", str(cs))
    monkeypatch.setenv("RUKI_RISK_STATE", str(rs))
    monkeypatch.setattr(orch_mod, "HEARTBEAT_FILE", tmp_path / "hb" / "heartbeat")
    return cs, rs


@pytest.fixture
def demo_config():
    return load_config(cli_env="demo", env={"RUKI_ENV": "demo"})


@pytest.fixture
def control():
    spec = importlib.util.spec_from_file_location("ruki_control_rehearsal", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Spy:
    """Broker uzerindeki yikici cagrilari sayar."""

    def __init__(self, broker):  # noqa: ANN001
        self.calls: list[str] = []
        for name in ("close_position", "cancel_order", "place_order"):
            real = getattr(broker, name)

            def wrap(*a, _n=name, _r=real, **k):  # noqa: ANN002, ANN003
                self.calls.append(_n)
                return _r(*a, **k)

            setattr(broker, name, wrap)


def _build(demo_config, calendar, broker):  # noqa: ANN001
    """main() ile ayni: yollar default_*() ile, broker dis."""
    o = Orchestrator(
        demo_config,
        broker=broker,
        calendar=calendar,
        control_state_path=default_state_path(),
        risk_state_path=default_risk_state_path(),
    )
    o.fx = FxBridge("CHF", provider=_Provider())
    o._currency_known = True
    return o


def _offline_tick(o, monkeypatch):  # noqa: ANN001
    monkeypatch.setattr(orch_mod, "now_utc", lambda: CLOSED)
    monkeypatch.setattr(o, "_load_event_calendar", lambda: None)
    monkeypatch.setattr(o, "_reconcile", lambda: None)
    monkeypatch.setattr(o, "_scan", lambda now: None)
    o._tick()


def test_restart_rehearsal(demo_config, calendar, paths, control, monkeypatch):  # noqa: ANN001
    cs, rs = paths
    broker = MockBroker(equity=demo_config.capital.initial_equity_usd)
    broker.set_market(MockMarket("AAPL", price=100.0))
    broker.connect()

    # ---- oturum 1: kurulum istisna firlatmaz (KeepAlive cokme dongusu olmasin)
    o1 = _build(demo_config, calendar, broker)
    assert not o1.kill.is_engaged

    # ---- zararla kapanis -> kalici, CEVRILMIS ozkaynak
    monkeypatch.setattr(pe_mod, "now_utc", lambda: MID_SESSION)
    pos = _open(o1, "AAPL")
    o1.paper.close_position("AAPL", "stop", pos.entry_price - 10.0, skip_broker=True)
    booked = o1.paper.state.equity
    initial = demo_config.capital.initial_equity_usd
    assert booked < initial
    saved = json.loads(rs.read_text())
    assert saved["equity"] == pytest.approx(booked)
    # kur cevrimi gercekten uygulandi: ham USD zararindan farkli (CHF'e bolunmus)
    raw_loss_usd = (pos.entry_price - 10.0 - pos.entry_price) * pos.size
    assert initial - booked == pytest.approx(abs(raw_loss_usd) / RATE, rel=0.05)

    # ---- drawdown kill: tepeyi yapay yukselt, tick tetiklesin
    o1.paper.state.peak_equity = booked / (1 - demo_config.risk.max_drawdown_pct - 0.05)
    o1._persist_risk_state()
    _offline_tick(o1, monkeypatch)
    assert o1.kill.is_engaged
    assert json.loads(cs.read_text())["engaged"] is True
    peak_at_kill = json.loads(rs.read_text())["peak_equity"]
    assert peak_at_kill > booked

    # ---- YENIDEN BASLAT
    spy = _Spy(broker)
    o2 = _build(demo_config, calendar, broker)
    assert o2.kill.is_engaged
    assert o2.paper.state.equity == pytest.approx(booked)
    assert o2.paper.state.peak_equity == pytest.approx(peak_at_kill)
    assert spy.calls == []  # acilista otomatik broker eylemi YOK
    _offline_tick(o2, monkeypatch)
    assert o2.kill.is_engaged and spy.calls == []

    # ---- operator: reset + rebase (control.py'nin kendi fonksiyonlari)
    assert control.main(["--reset", "dd incelendi", "--rebase-peak"]) == 0
    _offline_tick(o2, monkeypatch)
    assert not o2.kill.is_engaged
    assert o2.paper.state.peak_equity == pytest.approx(booked)
    assert json.loads(rs.read_text())["peak_equity"] == pytest.approx(booked)
    assert "rebase_request" not in json.loads(cs.read_text())

    # ---- YENIDEN BASLAT: acik kalir, rebase tekrarlanmaz
    o3 = _build(demo_config, calendar, broker)
    assert not o3.kill.is_engaged
    assert o3.paper.state.peak_equity == pytest.approx(booked)
    o3.paper.state.peak_equity = booked + 50.0  # sonraki bir tepe
    _offline_tick(o3, monkeypatch)
    assert not o3.kill.is_engaged
    assert o3.paper.state.peak_equity == pytest.approx(booked + 50.0)  # rebase ezmedi


def test_startup_with_demo_config_and_fresh_paths_raises_nothing(demo_config, calendar, paths):  # noqa: ANN001
    broker = MockBroker(equity=demo_config.capital.initial_equity_usd)
    o = _build(demo_config, calendar, broker)
    assert not o.kill.blocks_new_positions


def test_startup_with_corrupt_state_files_raises_nothing(demo_config, calendar, paths):  # noqa: ANN001
    cs, rs = paths
    cs.parent.mkdir(parents=True, exist_ok=True)
    cs.write_text("{oops")
    rs.write_text("garbage")
    broker = MockBroker(equity=demo_config.capital.initial_equity_usd)
    spy = _Spy(broker)
    o = _build(demo_config, calendar, broker)
    assert not o.kill.is_engaged and o.kill.blocks_new_positions
    assert spy.calls == []
