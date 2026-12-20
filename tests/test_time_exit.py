"""Sure bazli cikis — canli dongu backtest ile AYNI sozlesmeye uymali.

YAKALANAN GERCEK KUSUR (2026-09-10):
  Backtest motoru sure bazli cikisi uyguluyordu (`engine.py` ->
  `_close(..., "time")`), canli dongu UYGULAMIYORDU. Pozisyon yalnizca
  stop veya hedef vurulursa kapaniyordu.

  Somut sonucu: earnings_drift tezi "aciklamadan sonraki 5 gun"
  demesine ragmen canlida pozisyon 5. gunde kapanmiyordu. Stop 3xATR
  oldugu icin (DELL: giris 542.76, stop 437.59 — %19 asagida) o stop
  pratikte hic vurulmuyor ve pozisyon SURESIZ tutuluyordu.

  Bu, Bolum 9.3'un "ayni kod her yerde ayni davranir" sozlesmesinin
  ihlaliydi: backtest 5 gunde cikan bir stratejiyi olcuyor, canli
  sistem hic cikmayan bir stratejiyi calistiriyordu. Ayni isim, iki
  farkli strateji — ve fark ancak PnL'e bakinca fark edilirdi.

KURAL: sinyalin kendi `max_holding_days` degeri gecerlidir. Sinyal bir
sey soylemiyorsa pozisyona DOKUNULMAZ (kurtarilmis pozisyonlar boyledir
— hangi tezle acildiklari bilinmez, uydurma bir sure keyfi bir kapanis
demektir).
"""

from __future__ import annotations

import dataclasses

from datetime import timedelta

import pytest

from src.execution.mock_broker import MockBroker, MockMarket
from src.orchestrator import Orchestrator
from src.risk.engine import RiskDecision, Verdict
from src.risk.sizing import calculate_size
from tests.conftest import MID_SESSION, make_signal


@pytest.fixture
def orch(config, calendar):
    broker = MockBroker(equity=config.capital.initial_equity_usd)
    broker.set_market(MockMarket("AAPL", price=100.0))
    o = Orchestrator(config, broker=broker, calendar=calendar)
    o.broker.connect()
    return o


def _open(orch, *, holding_days: float | None, ts=MID_SESSION):  # noqa: ANN001
    """Verilen tutma penceresiyle bir pozisyon acar; giris anini dondurur.

    `entry_ts` GERCEK duvar saatinden gelir (`paper_engine.now_utc()`),
    sinyalin `ts` alanindan degil. Testin saatini oradan turetmesi
    kasitli: sure bazli cikis "sinyal ne zaman uretildi" degil
    "pozisyon ne zaman acildi" sorusuna gore olcmeli.
    """
    signal = dataclasses.replace(
        make_signal(ticker="AAPL", entry=100.0, ts=ts),
        max_holding_days=holding_days,
    )
    size = calculate_size(signal, 2000.0, orch.config.risk, margin_rate=0.20)
    decision = RiskDecision(verdict=Verdict.APPROVE, signal=signal, size=size)
    orch.paper.open_position(signal, decision, "AAPL")
    position = orch.paper.state.positions.get("AAPL")
    assert position is not None
    return position.entry_ts


def test_penceresi_dolan_pozisyon_kapanir(orch):
    """5 gunluk tez 5. gunde biter — stop vurulmasi BEKLENMEZ."""
    opened = _open(orch, holding_days=5.0)

    orch._close_expired_positions(opened + timedelta(days=5, minutes=1))

    assert "AAPL" not in orch.paper.state.positions, (
        "tutma penceresi doldu ama pozisyon acik kaldi — canli dongu "
        "backtest ile ayni davranmiyor"
    )
    assert orch.paper.state.closed[-1].exit_reason == "time"


def test_penceresi_dolmayan_pozisyon_durur(orch):
    """Erken kapatmak da ayni ihlaldir: 5 gunluk tez 3. gunde bitmez."""
    opened = _open(orch, holding_days=5.0)

    orch._close_expired_positions(opened + timedelta(days=3))

    assert "AAPL" in orch.paper.state.positions
    assert not orch.paper.state.closed


def test_penceresi_bilinmeyen_pozisyona_dokunulmaz(orch):
    """Kurtarilmis pozisyon: tezi bilinmiyor, sure UYDURULMAZ.

    `_recovery_signal` `max_holding_days` alanini bilerek BOS birakir.
    Bos bir pencereyi "0 gun" sayip pozisyonu hemen kapatmak, brokerdeki
    gercek bir pozisyonu keyfi bir anda tasfiye etmek olurdu.
    """
    opened = _open(orch, holding_days=None)

    orch._close_expired_positions(opened + timedelta(days=365))

    assert "AAPL" in orch.paper.state.positions, (
        "penceresi bilinmeyen pozisyon kapatildi — uydurma sureyle "
        "gercek pozisyon tasfiye ediliyor"
    )


def test_gun_ici_pencere_gun_ici_kapanir(orch):
    """Gun ici tez gun icinde biter: 2 saatlik pencere 2 saatte dolar.

    Sure bazli cikis GUN cinsinden olcer; gun ici bir strateji
    `max_holding_days` alanina kesirli deger yazar (2 saat = 0.0833).
    Bu testin varligi, gun ici cikisin ayrica bir kod yoluna ihtiyac
    duymadigini kilitler.
    """
    two_hours = 2 / 24
    opened = _open(orch, holding_days=two_hours)

    orch._close_expired_positions(opened + timedelta(hours=1))
    assert "AAPL" in orch.paper.state.positions, "1 saatte kapandi, pencere 2 saat"

    orch._close_expired_positions(opened + timedelta(hours=2, minutes=1))
    assert "AAPL" not in orch.paper.state.positions
    assert orch.paper.state.closed[-1].exit_reason == "time"


def test_yeniden_baslatma_tutma_saatini_sifirlamaz(orch):
    """Kurtarilan pozisyon GERCEK acilis saatini korur.

    YAKALANAN IKINCI KUSUR (ayni gun): `adopt_position` giris saatine
    her zaman `now_utc()` yaziyordu. Sonucu, sure bazli cikisi sessizce
    olu birakiyordu:

        pozisyon 10 Eylul 14:17'de acildi, penceresi 5 gun
        surec 11 Eylul'de yeniden baslar -> giris saati 11 Eylul olur
        surec 12 Eylul'de yeniden baslar -> giris saati 12 Eylul olur

    Gunluk yeniden baslatan bir sistemde 5 gunluk pencere ASLA dolmaz.
    Yani ilk duzeltme (sure bazli cikis) tek basina YETMEZ — saat de
    dogru olmali. Gercek acilis saati `positions.opened_at` icinde
    zaten duruyordu, yalnizca okunmuyordu.
    """
    from datetime import timedelta as _td

    from src.utils.timeutils import now_utc

    dort_gun_once = now_utc() - _td(days=4)
    signal = dataclasses.replace(
        make_signal(ticker="AAPL", entry=100.0), max_holding_days=5.0
    )

    class _BrokerPos:
        ticker = epic = "AAPL"
        size = 2.0
        entry_price = 100.0
        stop_price = 96.5
        take_profit = 107.0
        broker_deal_id = "deal-1"

    orch.paper.adopt_position(
        signal=signal, broker_position=_BrokerPos(), entry_ts=dort_gun_once
    )

    position = orch.paper.state.positions["AAPL"]
    assert position.entry_ts == dort_gun_once, "giris saati 'simdi'ye ezildi"

    # 4 gun once acilmis, penceresi 5 gun: 2 gun sonra dolmus olmali.
    orch._close_expired_positions(now_utc() + _td(days=2))
    assert "AAPL" not in orch.paper.state.positions, (
        "yeniden baslatma sonrasi pencere dolmadi — tutma saati sifirlanmis"
    )
    assert orch.paper.state.closed[-1].exit_reason == "time"
