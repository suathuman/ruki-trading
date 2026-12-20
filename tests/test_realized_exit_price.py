"""Cikis fiyati TAHMIN EDILMEZ, brokerden sorulur.

YAKALANAN KUSUR (2026-09-11, canli demo — ilk gercek bracket kapanisi):
  Mutabakat, brokerda kapanmis ama yerelde acik gorunen pozisyonu
  bulunca islem defterine bir kayit yazar. Ilk surum cikis fiyatini
  "bilmiyoruz, kotumser davranalim" diyerek STOP fiyatindan yaziyordu.

  Canlida olculdu ve YANLISTI:
      gercek kapanis : 508.55  ->  PnL  -56.45 USD
      deftere yazilan: 437.59  ->  PnL -173.70 USD   (3.1 kat)

  Asil tehlike bu degildi: HEDEF dolan bir islem de stoptan
  yazilacakti, yani KAZANAN islem deftere KAYBEDEN olarak gececekti.
  "Kotumser olmak", sistematik olarak yanlis olmanin mazereti degildir
  — hele o defteri kalibrasyon ve `reflect` okuyorken.

KURAL: broker TEK DOGRU KAYNAKTIR (Bolum 20.3) ve gerceklesen sonucu
zaten tutuyor. Sorulmayan sey uydurulmus olur.
"""

from __future__ import annotations

import pytest

from src.execution.broker_base import ClosedTrade


class _Poz:
    """Kapanmis sayilan yerel pozisyon."""

    def __init__(self, size=1.65, entry=542.76, stop=437.59, deal="d-1"):  # noqa: ANN001
        from src.core.types import Direction

        class _Sig:
            ticker = "DELL"

            class direction:  # noqa: N801
                sign = 1

        self.signal = _Sig()
        self.signal.direction = Direction.LONG
        self.size = size
        self.entry_price = entry
        self.stop = stop
        self.broker_deal_id = deal


def _orch(monkeypatch, config, calendar, closed_trade):  # noqa: ANN001
    from src.execution.mock_broker import MockBroker, MockMarket
    from src.orchestrator import Orchestrator

    broker = MockBroker(equity=config.capital.initial_equity_usd)
    broker.set_market(MockMarket("DELL", price=500.0))
    o = Orchestrator(config, broker=broker, calendar=calendar)
    o.broker.connect()
    monkeypatch.setattr(o.broker, "get_closed_trade", lambda _id: closed_trade, raising=False)
    return o


def test_cikis_fiyati_brokerin_gerceklesen_pnl_inden_turetilir(monkeypatch, config, calendar):
    """1) Broker gecmisi varsa O kullanilir.

    Hesap CHF, enstruman USD. Broker PnL'i HESAP biriminde gelir ve
    enstruman birimine cevrilmeden kullanilamaz — cevrilmezse hata
    tam olarak kur kadar olur ve sessizdir.
    """
    o = _orch(monkeypatch, config, calendar,
              ClosedTrade(broker_deal_id="d-1", pnl_account_ccy=-45.83, currency="USD"))
    monkeypatch.setattr(o.fx, "rate", lambda *_a, **_k: 1.0)
    o.fx.account_currency = "USD"

    fiyat, kaynak = o._realized_exit_price(_Poz())

    # cikis = giris + pnl/(adet*yon) = 542.76 + (-45.83/1.65)
    assert fiyat == pytest.approx(542.76 - 45.83 / 1.65, rel=1e-9)
    assert kaynak == "broker gerceklesen"
    # STOP'a DUSMEDI — asil regresyon korumasi bu.
    assert fiyat > 437.59 + 50


def test_kur_bilinmiyorsa_broker_kaydi_ATLANIR(monkeypatch, config, calendar):
    """Yanlis kur, yanlis PnL demektir ve sessizdir — cevirmektense atla."""
    o = _orch(monkeypatch, config, calendar,
              ClosedTrade(broker_deal_id="d-1", pnl_account_ccy=-41.36, currency="CHF"))
    o.fx.account_currency = "USD"     # broker CHF diyor, kopru USD — uyusmuyor

    fiyat, kaynak = o._realized_exit_price(_Poz())

    assert kaynak != "broker gerceklesen", "uyusmayan para birimiyle cevrim yapildi"


def test_broker_gecmis_vermiyorsa_stop_KULLANILMAZ(monkeypatch, config, calendar):
    """Geri cekilme kotasyona ya da girise olur — stopa ASLA."""
    o = _orch(monkeypatch, config, calendar, None)

    fiyat, kaynak = o._realized_exit_price(_Poz())

    assert fiyat != pytest.approx(437.59), (
        "cikis yine stop fiyatindan yazildi — kazanan islem kaybeden gorunur"
    )
    assert kaynak in ("canli kotasyon (tahmin)", "bilinmiyor (PnL sifir yazildi)")


def test_hicbir_sey_bilinmiyorsa_PnL_sifir(monkeypatch, config, calendar):
    """Bilmemek, uydurma bir zarar yazmak icin gerekce degil."""
    o = _orch(monkeypatch, config, calendar, None)
    o.stream = None

    fiyat, kaynak = o._realized_exit_price(_Poz())

    assert fiyat == pytest.approx(542.76)   # = giris, yani PnL sifir
    assert "bilinmiyor" in kaynak


def test_kaynak_etiketi_defterde_gorunur(monkeypatch, config, calendar):
    """Her yol KENDINI ADLANDIRIR.

    Islem defterine bakan biri, o satirin olculmus mu tahmin mi
    oldugunu gorebilmeli; ikisi ayni bicimde gorunurse defter
    oldugundan emin gorunur.
    """
    etiketler = set()
    for trade in (ClosedTrade("d-1", -45.83, "USD"), None):
        o = _orch(monkeypatch, config, calendar, trade)
        monkeypatch.setattr(o.fx, "rate", lambda *_a, **_k: 1.0)
        o.fx.account_currency = "USD"
        etiketler.add(o._realized_exit_price(_Poz())[1])

    assert len(etiketler) > 1, "farkli guvenilirlikteki yollar ayni etiketi tasiyor"
