"""Risk muhasebesi: para birimi (A), yeniden baslatma kaliciligi (B), acik zarar (C)."""

from __future__ import annotations

import json
import logging
import os
from datetime import timedelta

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import src.backtest.paper_engine as pe_mod
import src.orchestrator as orch_mod
from src.execution.fx_bridge import FxBridge
from src.execution.mock_broker import MockBroker, MockMarket
from src.orchestrator import Orchestrator
from src.risk.state_store import RiskStateStore, default_path
from tests.conftest import MID_SESSION
from tests.test_orchestrator_characterization import _open

NOW = MID_SESSION


class _Quote:
    def __init__(self, rate):  # noqa: ANN001
        self.rate = rate


class _Provider:
    def __init__(self, rate):  # noqa: ANN001
        self._rate = rate

    def get(self, when, base, quote):  # noqa: ANN001, ARG002
        return _Quote(self._rate) if self._rate is not None else None


def _orch(config, calendar, risk_state_path=None, rate=1.15):  # noqa: ANN001
    broker = MockBroker(equity=config.capital.initial_equity_usd)
    for t in ("AAPL", "XOM"):
        broker.set_market(MockMarket(t, price=100.0))
    kw = {} if risk_state_path is None else {"risk_state_path": risk_state_path}
    o = Orchestrator(config, broker=broker, calendar=calendar, **kw)
    o.broker.connect()
    o.fx = FxBridge("CHF", provider=_Provider(rate))
    o._currency_known = True
    return o


@pytest.fixture(autouse=True)
def _fixed_clock(monkeypatch):
    monkeypatch.setattr(pe_mod, "now_utc", lambda: NOW)
    monkeypatch.setattr(orch_mod, "now_utc", lambda: NOW)


def _lose(o, ticker="AAPL"):  # noqa: ANN001
    """Pozisyon ac, stop'ta kapat; kaydi dondur."""
    pos = _open(o, ticker)
    return o.paper.close_position(ticker, "stop", pos.entry_price - 10.0, skip_broker=True)


# --------------------------------------------------------------------------- A
class TestCurrency:
    def test_loss_is_converted_to_account_currency(self, config, calendar):
        o = _orch(config, calendar, rate=1.15)
        start = o.paper.state.equity
        rec = _lose(o)
        assert rec.pnl_usd < 0
        assert o.paper.state.equity == pytest.approx(start + rec.pnl_usd / 1.15)
        assert o.paper.state.realized_pnl_today == pytest.approx(rec.pnl_usd / 1.15)
        assert o.paper.state.realized_pnl_week == pytest.approx(rec.pnl_usd / 1.15)

    def test_trade_record_stays_in_instrument_currency(self, config, calendar):
        recs = []
        for rate in (1.0, 2.0):
            o = _orch(config, calendar, rate=rate)
            recs.append(_lose(o))
        assert recs[0].pnl_usd == pytest.approx(recs[1].pnl_usd)

    def test_unknown_rate_falls_back_to_identity_and_warns(self, config, calendar, caplog):
        o = _orch(config, calendar, rate=None)
        start = o.paper.state.equity
        with caplog.at_level(logging.WARNING):
            rec = _lose(o)
        assert o.paper.state.equity == pytest.approx(start + rec.pnl_usd)
        assert any("kur" in r.getMessage().lower() for r in caplog.records)

    def test_engine_default_is_identity(self, config, calendar):
        o = _orch(config, calendar)
        o.paper.pnl_to_account = None
        start = o.paper.state.equity
        rec = _lose(o)
        assert o.paper.state.equity == pytest.approx(start + rec.pnl_usd)


# --------------------------------------------------------------------------- B
class TestPersistence:
    def test_close_persists_and_restart_restores(self, config, calendar, tmp_path):
        p = tmp_path / "rs.json"
        o = _orch(config, calendar, p)
        _lose(o)
        st_ = o.paper.state
        assert p.exists()
        o2 = _orch(config, calendar, p)
        assert o2.paper.state.equity == pytest.approx(st_.equity)
        assert o2.paper.state.peak_equity == pytest.approx(st_.peak_equity)
        assert o2.paper.state.realized_pnl_today == pytest.approx(st_.realized_pnl_today)
        assert o2.paper.state.realized_pnl_week == pytest.approx(st_.realized_pnl_week)
        assert o2.paper.state.trades_this_week == st_.trades_this_week == 1
        assert o2.state.equity == pytest.approx(st_.equity)

    def test_next_day_keeps_week_drops_day(self, config, calendar, tmp_path, monkeypatch):
        p = tmp_path / "rs.json"
        o = _orch(config, calendar, p)
        _lose(o)
        monkeypatch.setattr(orch_mod, "now_utc", lambda: NOW + timedelta(days=1))
        o2 = _orch(config, calendar, p)
        assert o2.paper.state.realized_pnl_today == 0.0
        assert o2.paper.state.realized_pnl_week == pytest.approx(o.paper.state.realized_pnl_week)
        assert o2.paper.state.trades_this_week == 1
        assert o2.paper.state.equity == pytest.approx(o.paper.state.equity)

    def test_next_week_resets_counters_keeps_equity_and_peak(self, config, calendar, tmp_path, monkeypatch):
        p = tmp_path / "rs.json"
        o = _orch(config, calendar, p)
        _lose(o)
        monkeypatch.setattr(orch_mod, "now_utc", lambda: NOW + timedelta(days=8))
        o2 = _orch(config, calendar, p)
        assert o2.paper.state.realized_pnl_week == 0.0
        assert o2.paper.state.trades_this_week == 0
        assert o2.paper.state.equity == pytest.approx(o.paper.state.equity)
        assert o2.paper.state.peak_equity == pytest.approx(o.paper.state.peak_equity)

    @pytest.mark.parametrize("content", ["{not json", "[]", '{"equity": "x"}', '{"equity": NaN}'])
    def test_corrupt_file_starts_from_config_with_one_critical(self, config, calendar, tmp_path, content):
        p = tmp_path / "rs.json"
        p.write_text(content)
        o = _orch(config, calendar, p)
        assert o.paper.state.equity == config.capital.initial_equity_usd
        crit = [a for a in o.notifier._read_all() if "risk" in a.text.lower()]
        assert len(crit) == 1
        assert p.read_text() == content
        assert list(tmp_path.glob("rs.json.corrupt-*"))  # kanit kopyasi

    def test_no_path_means_no_persistence(self, config, calendar, tmp_path):
        o = _orch(config, calendar, None)
        _lose(o)
        assert not list(tmp_path.glob("*risk*"))

    def test_open_is_persisted_too(self, config, calendar, tmp_path):
        p = tmp_path / "rs.json"
        o = _orch(config, calendar, p)
        _open(o, "AAPL")
        assert json.loads(p.read_text())["trades_this_week"] == 1

    def test_adopt_without_counting(self, config, calendar):
        o = _orch(config, calendar)
        pos = _open(o, "AAPL")
        bpos = o.broker.get_positions()[0]
        del o.paper.state.positions["AAPL"]
        before = o.paper.state.trades_this_week
        o.paper.adopt_position(pos.signal, bpos, count_trade=False)
        assert o.paper.state.trades_this_week == before

    def test_env_override_and_default(self, monkeypatch, tmp_path):
        monkeypatch.setenv("RUKI_RISK_STATE", str(tmp_path / "x.json"))
        assert default_path() == tmp_path / "x.json"
        monkeypatch.delenv("RUKI_RISK_STATE")
        assert default_path().name == "risk_state.json" and default_path().parent.name == "data"

    def test_store_atomic_roundtrip(self, tmp_path, config, calendar):
        o = _orch(config, calendar)
        s = RiskStateStore(tmp_path / "a" / "b.json")
        assert s.load() is None
        s.save(o.paper.state)
        assert s.load()["equity"] == o.paper.state.equity
        assert not list((tmp_path / "a").glob("*.tmp"))

    def test_main_passes_default_path(self):
        import inspect

        assert "risk_state_path=" in inspect.getsource(orch_mod.main)


# --------------------------------------------------------------------------- C
class TestUnrealized:
    def test_open_loss_lowers_gated_equity_not_peak(self, config, calendar):
        o = _orch(config, calendar)
        _open(o, "AAPL")
        o.broker.set_price("AAPL", 80.0)
        o._reconcile()
        gated = o._portfolio_state(NOW)
        assert gated.equity < o.paper.state.equity
        assert gated.peak_equity == o.paper.state.peak_equity
        assert o.paper.state.equity == config.capital.initial_equity_usd  # defter dokunulmaz

    def test_open_profit_never_raises_equity(self, config, calendar):
        o = _orch(config, calendar)
        _open(o, "AAPL")
        o.broker.set_price("AAPL", 130.0)
        o._reconcile()
        assert o._portfolio_state(NOW).equity == o.paper.state.equity

    def test_unknown_is_zero(self, config, calendar):
        o = _orch(config, calendar)
        _open(o, "AAPL")
        o._unrealized_by_deal = {}
        assert o._portfolio_state(NOW).equity == o.paper.state.equity

    def test_closed_position_loss_is_not_double_counted(self, config, calendar):
        o = _orch(config, calendar)
        _open(o, "AAPL")
        o.broker.set_price("AAPL", 80.0)
        o._reconcile()
        assert o._portfolio_state(NOW).equity < o.paper.state.equity
        rec = o.paper.close_position("AAPL", "stop", 80.0, skip_broker=True)
        assert rec.pnl_usd < 0
        # reconcile henuz kosmadi (60 sn): kapanan pozisyonun zarari tekrar sayilmaz
        assert o._portfolio_state(NOW).equity == o.paper.state.equity

    def test_only_locally_held_positions_count(self, config, calendar):
        o = _orch(config, calendar)
        pos = _open(o, "AAPL")
        o._unrealized_by_deal = {pos.broker_deal_id: -50.0, "ghost": -1000.0}
        assert o._portfolio_state(NOW).equity == pytest.approx(o.paper.state.equity - 50.0)

    def test_reconcile_error_keeps_last_known(self, config, calendar, monkeypatch):
        from src.execution.broker_base import BrokerError

        o = _orch(config, calendar)
        _open(o, "AAPL")
        o.broker.set_price("AAPL", 80.0)
        o._reconcile()
        before = o._portfolio_state(NOW).equity
        assert before < o.paper.state.equity

        def boom():
            raise BrokerError("down")

        monkeypatch.setattr(o.broker, "get_positions", boom)
        o._reconcile()
        assert o._portfolio_state(NOW).equity == before

    @settings(max_examples=200, deadline=None,
              suppress_health_check=[HealthCheck.function_scoped_fixture])
    @given(u=st.one_of(st.none(), st.floats(allow_nan=True, allow_infinity=True)))
    def test_gated_never_exceeds_booked(self, u, config, calendar):
        o = _orch(config, calendar)
        pos = _open(o, "AAPL")
        o._unrealized_by_deal = {pos.broker_deal_id: u}
        gated = o._portfolio_state(NOW).equity
        assert gated <= o.paper.state.equity


# ------------------------------------------------------------------ rebase / recovery
def _control_mod():
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "ruki_control_rb", Path(__file__).resolve().parents[1] / "scripts" / "control.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestRebase:
    def test_rebase_without_reset_is_rejected(self, tmp_path, monkeypatch):
        monkeypatch.setenv("RUKI_CONTROL_STATE", str(tmp_path / "cs.json"))
        with pytest.raises(SystemExit):
            _control_mod().main(["--pause", "--rebase-peak"])
        assert not (tmp_path / "cs.json").exists()

    def test_reset_with_rebase_writes_request(self, tmp_path, monkeypatch):
        monkeypatch.setenv("RUKI_CONTROL_STATE", str(tmp_path / "cs.json"))
        assert _control_mod().main(["--reset", "dd kontrol edildi", "--rebase-peak"]) == 0
        d = json.loads((tmp_path / "cs.json").read_text())
        assert d["rebase_request"]["note"] == "dd kontrol edildi" and d["rebase_request"]["at"]

    def test_plain_reset_has_no_request(self, tmp_path, monkeypatch):
        monkeypatch.setenv("RUKI_CONTROL_STATE", str(tmp_path / "cs.json"))
        _control_mod().main(["--reset", "x"])
        assert "rebase_request" not in json.loads((tmp_path / "cs.json").read_text())

    def _dd_kill(self, config, calendar, tmp_path):
        cs, rs = tmp_path / "cs.json", tmp_path / "rs.json"
        os.environ["RUKI_CONTROL_STATE"] = str(cs)  # monkeypatch autouse fixture geri alir
        broker = MockBroker(equity=config.capital.initial_equity_usd)
        broker.set_market(MockMarket("AAPL", price=100.0))
        o = Orchestrator(config, broker=broker, calendar=calendar,
                         control_state_path=cs, risk_state_path=rs)
        o.broker.connect()
        o.paper.state.peak_equity = 2000.0
        o.paper.state.equity = 1500.0  # %25 dd
        o._persist_risk_state()
        return o, cs, rs

    def test_rebase_applied_once_and_persisted(self, config, calendar, tmp_path):
        o, cs, rs = self._dd_kill(config, calendar, tmp_path)
        o.kill.on_drawdown(0.25, 0.10)
        ctl = _control_mod()
        ctl.main(["--reset", "dd incelendi", "--rebase-peak"])
        o._sync_control_state()
        assert not o.kill.is_engaged
        assert o.paper.state.peak_equity == pytest.approx(1500.0)
        assert json.loads(rs.read_text())["peak_equity"] == pytest.approx(1500.0)
        assert any("dd incelendi" in a.text for a in o.notifier._read_all())
        # ikinci kez uygulanmaz: tepe yukselip duser, istek yeniden tepeyi ezmez
        o.paper.state.peak_equity = 1800.0
        o._sync_control_state()
        assert o.paper.state.peak_equity == 1800.0
        # restart sonrasi da uygulanmaz
        o2 = Orchestrator(config, broker=o.broker, calendar=calendar,
                          control_state_path=cs, risk_state_path=rs)
        o2.paper.state.peak_equity = 1900.0
        o2._sync_control_state()
        assert o2.paper.state.peak_equity == 1900.0

    def test_plain_reset_keeps_peak(self, config, calendar, tmp_path):
        o, cs, rs = self._dd_kill(config, calendar, tmp_path)
        o.kill.on_drawdown(0.25, 0.10)
        _control_mod().main(["--reset", "x"])
        o._sync_control_state()
        assert not o.kill.is_engaged
        assert o.paper.state.peak_equity == 2000.0

    def test_rebase_waits_while_kill_engaged(self, config, calendar, tmp_path):
        o, cs, rs = self._dd_kill(config, calendar, tmp_path)
        o.kill.on_drawdown(0.25, 0.10)
        d = json.loads(cs.read_text())
        d["rebase_request"] = {"note": "n", "at": "2999-01-01T00:00:00+00:00"}
        cs.write_text(json.dumps(d))
        o._sync_control_state()
        assert o.kill.is_engaged and o.paper.state.peak_equity == 2000.0


class TestStartupRecoveryFlag:
    def test_week_restored_flag_cleared_after_recovery(self, config, calendar):
        o = _orch(config, calendar)
        o._risk_week_restored = True
        o._recover_positions()
        assert o._risk_week_restored is False
