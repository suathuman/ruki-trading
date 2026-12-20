"""Brokerin REDDETTIGI kapatma, yerelde 'kapandi' diye yazilmamali.

KUSUR: close_position, close sonucu FILLED degilse bile defter kaydi
yaziyor, yerel pozisyonu siliyor ve mark_closed cagiriyordu; brokerda
pozisyon acik kalirdi (stopsuz/izlenmeyen hayalet).
"""

from __future__ import annotations

import pytest

from src.execution.broker_base import OrderResult, OrderStatus
from tests.test_trade_book import _ac, _broker_ve_emir


@pytest.fixture
def eng(config):  # noqa: ANN001
    from src.backtest.paper_engine import PaperEngine

    broker, orders = _broker_ve_emir(config)
    return PaperEngine(config, broker, orders), broker


def test_reddedilen_kapatma_yerel_kaydi_silmez(eng, config):  # noqa: ANN001
    e, broker = eng
    _ac(e, config)
    broker.close_position = lambda deal_id, size=None: OrderResult(
        deal_id, OrderStatus.REJECTED, reject_reason="HTTP 500")

    with pytest.raises(RuntimeError):
        e.close_position("AAPL", reason="time")

    assert "AAPL" in e.state.positions
    assert e.state.closed == []
    assert e.state.realized_pnl_today == 0.0
    assert len(broker.get_positions()) == 1


def test_brokerda_zaten_kapaliysa_yerel_kapanir(eng, config):  # noqa: ANN001
    e, broker = eng
    _ac(e, config)
    pos = broker.get_positions()[0]
    broker.close_position(pos.broker_deal_id)  # stop/hedef brokerda doldu
    rec = e.close_position("AAPL", reason="time")
    assert rec is not None
    assert "AAPL" not in e.state.positions


def test_brokerda_kapaliysa_gerceklesen_cikis_fiyati_kullanilir(eng, config):  # noqa: ANN001
    e, broker = eng
    _ac(e, config)
    pos = broker.get_positions()[0]
    broker.close_position(pos.broker_deal_id)
    e.exit_price_resolver = lambda position: (123.0, "broker gerceklesen")
    rec = e.close_position("AAPL", reason="time")
    assert rec.exit_price == 123.0


def test_filled_kapatma_seviyesiz_ise_gerceklesen_cikis_fiyati_cozulur(eng, config):  # noqa: ANN001
    """FILLED ama onay seviyesi yok: giris fiyatini cikis saymak (PnL 0) yerine resolver."""
    e, broker = eng
    _ac(e, config)
    broker.close_position = lambda deal_id, size=None: OrderResult(
        deal_id, OrderStatus.FILLED, broker_deal_id=deal_id, filled_price=None)
    e.exit_price_resolver = lambda position: (123.0, "broker gerceklesen")
    rec = e.close_position("AAPL", reason="time")
    assert rec.exit_price == 123.0


def test_pending_kapatmanin_onay_seviyesi_brokerda_kapaliysa_kullanilir(eng, config):  # noqa: ANN001
    """Durumu belirsiz (PENDING) ama fiyat tasiyan onay: pozisyon brokerda artik
    yoksa bu fiyat, giris fiyatina (PnL 0) dusmekten iyidir."""
    e, broker = eng
    _ac(e, config)
    pos = broker.get_positions()[0]
    broker.close_position(pos.broker_deal_id)  # brokerda gercekten kapandi
    broker.close_position = lambda deal_id, size=None: OrderResult(
        deal_id, OrderStatus.PENDING, broker_deal_id=deal_id, filled_price=111.0)
    rec = e.close_position("AAPL", reason="time")
    assert rec.exit_price == 111.0
