"""Mutabakat testleri (Bolum 14.3, Bolum 24 kabul kriteri).

"Mutabakat uyusmazligi simule edildi, dogru davranis gosterildi."
"""

from __future__ import annotations

import pytest

from src.core.types import Direction
from src.execution.broker_base import BrokerPosition
from src.execution.mock_broker import MockBroker, MockMarket
from src.execution.reconciler import DiscrepancyKind, LocalPosition, Reconciler
from src.risk.killswitch import KillSwitch


@pytest.fixture
def broker() -> MockBroker:
    b = MockBroker()
    b.set_market(MockMarket("AAPL", 100.0))
    b.connect()
    return b


@pytest.fixture
def reconciler(broker):
    return Reconciler(broker, KillSwitch())


def _local(deal_id, ticker="AAPL", direction=Direction.LONG, size=5.0, stop=96.5):
    return LocalPosition(deal_id, ticker, ticker, direction, size, 100.0, stop)


def test_bos_taraflar_temiz(reconciler):
    report = reconciler.reconcile([])
    assert report.is_clean
    assert not reconciler.trading_halted


def test_hayalet_pozisyon_yakalanir(reconciler, broker):
    """Brokerda var, yerelde yok — modulun varlik sebebi."""
    broker.inject_ghost_position(
        BrokerPosition("GHOST-1", "AAPL", "AAPL", Direction.LONG, 5.0, 100.0, 96.5, 107.0)
    )
    report = reconciler.reconcile([])
    assert not report.is_clean
    assert report.discrepancies[0].kind is DiscrepancyKind.GHOST_POSITION
    assert reconciler.trading_halted, "uyusmazlikta yeni islem durmali"
    assert reconciler.kill.is_paused


def test_yerelde_var_brokerda_yok(reconciler):
    report = reconciler.reconcile([_local("MOCK-000001")])
    assert report.discrepancies[0].kind is DiscrepancyKind.MISSING_POSITION
    assert report.discrepancies[0].auto_correctable


def test_boyut_uyusmazligi(reconciler, broker):
    broker.inject_ghost_position(
        BrokerPosition("D1", "AAPL", "AAPL", Direction.LONG, 3.0, 100.0, 96.5, 107.0)
    )
    report = reconciler.reconcile([_local("D1", size=5.0)])
    kinds = {d.kind for d in report.discrepancies}
    assert DiscrepancyKind.SIZE_MISMATCH in kinds


def test_yon_uyusmazligi_kill_switch_tetikler(reconciler, broker):
    """Ters pozisyon = sistem durumu hakkinda temelden yaniliyor.
    Otomatik duzeltme YOK, kill switch VAR."""
    broker.inject_ghost_position(
        BrokerPosition("D2", "AAPL", "AAPL", Direction.SHORT, 5.0, 100.0, 103.5, 93.0)
    )
    report = reconciler.reconcile([_local("D2", direction=Direction.LONG)])
    assert report.requires_manual
    assert report.kill_switch_triggered
    assert reconciler.kill.is_engaged


def test_stopsuz_pozisyon_kill_switch_tetikler(reconciler, broker):
    """Bolum 24: her pozisyonun broker tarafinda stop'u olmali."""
    broker.inject_ghost_position(
        BrokerPosition("D3", "AAPL", "AAPL", Direction.LONG, 5.0, 100.0, None, 107.0)
    )
    report = reconciler.reconcile([_local("D3")])
    assert any(d.kind is DiscrepancyKind.MISSING_STOP for d in report.discrepancies)
    assert report.kill_switch_triggered


def test_broker_okunamazsa_kill_switch(broker):
    kill = KillSwitch()
    rec = Reconciler(broker, kill)
    broker.simulate_disconnect()
    report = rec.reconcile([])
    assert report.error is not None
    assert kill.is_engaged, "broker okunamiyorsa guvenli duruma gecilmeli"


def test_otomatik_duzeltme_uygulanir(reconciler, broker):
    broker.inject_ghost_position(
        BrokerPosition("G9", "AAPL", "AAPL", Direction.LONG, 2.0, 100.0, 96.5, 107.0)
    )
    applied: list[str] = []

    def fix(discrepancies, broker_positions):
        applied.extend(d.identifier for d in discrepancies)
        return [d.identifier for d in discrepancies]

    report = reconciler.reconcile([], apply_corrections=fix)
    assert applied == ["G9"]
    assert report.corrected == ["G9"]
    assert not report.kill_switch_triggered, "duzeltilebilir uyusmazlik kill switch tetiklememeli"


def test_durdurma_manuel_kaldirilir(reconciler, broker):
    broker.inject_ghost_position(
        BrokerPosition("G1", "AAPL", "AAPL", Direction.LONG, 1.0, 100.0, 96.5, 107.0)
    )
    reconciler.reconcile([])
    assert reconciler.trading_halted
    with pytest.raises(ValueError):
        reconciler.clear_halt("")
    reconciler.clear_halt("hayalet pozisyon yerele islendi, kontrol edildi")
    assert not reconciler.trading_halted
