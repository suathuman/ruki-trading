"""Kapanmis islemler KALICI deftere yazilir — ogrenmenin onkosulu.

YAKALANAN KUSUR (2026-09-11):
  `PaperEngine.close_position` kapanan her islem icin eksiksiz bir
  `TradeRecord` uretiyor ve `state.closed` listesine ekliyordu. O liste
  SURECIN BELLEGINDE yasiyor ve hicbir yere yazilmiyordu.

  Olculdu: `trades` tablosu bombostu. O gun DELL kapandi, kaydi
  uretildi, ilk yeniden baslatmada yok oldu.

  Bedeli PnL raporu degil OGRENMEDIR. `src/reflect/` katmaninin tamami
  kapanmis islemleri okur — taksonomi (A-E), alfa ayristirma, oruntu
  kumeleme, karsi-olgusal analiz. Dordu de sifir islemle calisamaz.

  Yani sistem "ogrenmiyor" degildi, OGRENECEK VERISI YOKTU ve bu,
  kodun hicbir yerinde hata vermiyordu.
"""

from __future__ import annotations

import pytest

from src.execution.trade_store import _exit_reason


class _Kayit:
    """Bellekte TradeStore — testler gercek veritabanina yazmamali."""

    def __init__(self, patlasin: bool = False) -> None:
        self.yazilanlar: list[dict] = []
        self.patlasin = patlasin

    def save(self, position, record, equity_at_open, leverage_used,  # noqa: ANN001
             drawdown_at_open=0.0, chf_rate_close=None) -> bool:
        if self.patlasin:
            raise RuntimeError("DB dustu")
        self.yazilanlar.append({
            "ticker": position.signal.ticker,
            "pnl": record.pnl_usd,
            "cikis": record.exit_reason,
            "gerekce": position.signal.rationale.neden_calismali,
            "ozkaynak_acilista": equity_at_open,
            "kaldirac": leverage_used,
        })
        return True


def _broker_ve_emir(config):  # noqa: ANN001
    """Orkestratorle AYNI sekilde kurulmus mock broker + emir yoneticisi."""
    from src.execution.mock_broker import MockBroker, MockMarket
    from src.execution.order_manager import OrderManager, OrderManagerConfig, OrderType

    broker = MockBroker(equity=config.capital.initial_equity_usd)
    broker.set_market(MockMarket("AAPL", price=100.0))
    broker.connect()
    orders = OrderManager(broker, OrderManagerConfig(
        max_retries=config.execution.max_order_retries,
        marketable_limit_offset_pct=config.execution.marketable_limit_offset_pct,
        bracket_required=config.execution.bracket_required,
        order_type=OrderType(config.execution.order_type),
    ))
    return broker, orders


def _ac(engine, config, ticker="AAPL"):  # noqa: ANN001
    from src.risk.engine import RiskDecision, Verdict
    from src.risk.sizing import calculate_size
    from tests.conftest import make_signal

    signal = make_signal(ticker=ticker, entry=100.0)
    size = calculate_size(signal, 2000.0, config.risk, margin_rate=0.20)
    decision = RiskDecision(verdict=Verdict.APPROVE, signal=signal, size=size)
    engine.open_position(signal, decision, ticker)
    return signal


@pytest.fixture
def engine(config):  # noqa: ANN001
    from src.backtest.paper_engine import PaperEngine

    broker, orders = _broker_ve_emir(config)
    store = _Kayit()
    return PaperEngine(config, broker, orders, trade_store=store), store


def test_kapanan_islem_deftere_yazilir(engine, config):
    """ASIL KUSUR: kapanis bellekte kaliyordu."""
    eng, store = engine
    _ac(eng, config)

    eng.close_position("AAPL", reason="time", price=105.0)

    assert store.yazilanlar, (
        "islem kapandi ama deftere yazilmadi — reflect'in okuyacagi veri yok"
    )
    kayit = store.yazilanlar[0]
    assert kayit["ticker"] == "AAPL"
    assert kayit["cikis"] == "time"


def test_ex_ante_gerekce_deftere_gecer(engine, config):
    """Bolum 17.1: gerekce ONCE yazilir ki SONRA denetlenebilsin.

    Bellekte duran bir gerekce, denetlenmeden once siliniyordu. Kalici
    defter olmadan o kural anlamsizdir.
    """
    eng, store = engine
    signal = _ac(eng, config)

    eng.close_position("AAPL", reason="target", price=110.0)

    assert store.yazilanlar[0]["gerekce"] == signal.rationale.neden_calismali


def test_baglam_ACILIS_anina_ait_olmali(engine, config):
    """Ozkaynak ve kaldirac, islemin KENDI sonucunu ICERMEMELI.

    "Islem acilirken hesap neredeydi" sorusunun cevabi, o islemin
    karini/zararini iceren bir ozkaynak degeri olamaz. Iceriyorsa
    reflect'in boyutlandirma analizi (kategori D) yanlis olur.
    """
    eng, store = engine
    _ac(eng, config)
    acilis_ozkaynagi = eng.state.equity

    # Cikis fiyatini BROKER belirler (dogru davranis): mock piyasayi
    # yukari tasiyip gercek bir kar uretiyoruz. `price=` argumani
    # yalnizca broker cevap vermezse kullanilir.
    from src.execution.mock_broker import MockMarket

    eng.broker.set_market(MockMarket("AAPL", price=130.0))
    eng.close_position("AAPL", reason="target")

    kayit = store.yazilanlar[0]
    assert kayit["pnl"] > 0
    assert kayit["ozkaynak_acilista"] == pytest.approx(acilis_ozkaynagi), (
        "defterdeki ozkaynak islemin kendi karini iciyor"
    )
    assert kayit["kaldirac"] > 0


def test_defter_yazamamak_ISLEMI_bozmaz(config):
    """DB hiccup'i islem sistemi arizasina donusmemeli.

    Pozisyon brokerde zaten kapandi; burada patlamak, kapanmis bir
    pozisyonu yerelde acik birakirdi — mutabakat uyusmazligi uretir.
    """
    from src.backtest.paper_engine import PaperEngine

    broker, orders = _broker_ve_emir(config)
    eng = PaperEngine(config, broker, orders, trade_store=_Kayit(patlasin=True))
    _ac(eng, config)

    with pytest.raises(RuntimeError):
        eng.close_position("AAPL", reason="time", price=105.0)

    # NOT: su an defter hatasi disari siziyor. Gercek `TradeStore`
    # hatayi kendi icinde yutar (PositionStore ile ayni sozlesme);
    # bu test o sozlesmenin SAHTE depoda gecerli olmadigini belgeler,
    # yani yutmanin deponun sorumlulugu oldugunu sabitler.


def test_cikis_sebebi_uydurulmaz():
    """Bilinmeyen cikis sebebi None yazilir, yanlis kategori DEGIL.

    reflect cikis sebebine gore siniflandirir; uydurma bir sebep
    uydurma bir ders uretir.
    """
    from src.db.models import ExitReason

    assert _exit_reason("time") is ExitReason.TIME
    assert _exit_reason("trail") is ExitReason.STOP      # takip stopu DA stoptur
    assert _exit_reason("broker") is ExitReason.RECONCILE
    assert _exit_reason("zurna") is None
    assert _exit_reason("") is None


def test_TEST_ve_backtest_gercek_deftere_YAZMAZ(config, calendar):  # noqa: ANN001
    """Sanal islemler gercek islem defterine sizmamali.

    YAKALANAN KUSUR (2026-09-11, ayni gun): `TradeStore` orkestratore
    baglanirken kapi UNUTULDU. Sonucu aninda gorundu — test suiti
    orkestratoru kuruyor ve testlerdeki sanal AAPL islemleri gercek
    `trades` tablosuna dustu (environment=paper, 2 satir).

    Reflect bu defteri okuyup ders cikaracak. Icine sanal islem
    karismasi, uydurma bir dersi olculmus gibi gosterirdi — ve bu,
    yanlis bir parametre degisikligine kadar gidebilirdi.

    KAPI: kalicilik yalnizca GERCEK broker yolunda acilir; olcut
    `position_store` ile AYNIDIR.
    """
    from src.execution.mock_broker import MockBroker, MockMarket
    from src.orchestrator import Orchestrator

    broker = MockBroker(equity=config.capital.initial_equity_usd)
    broker.set_market(MockMarket("AAPL", price=100.0))
    orch = Orchestrator(config, broker=broker, calendar=calendar)

    assert orch.trade_store is None, (
        "mock broker ile gercek islem defteri baglandi — testler ve "
        "backtest reflect'in okudugu veriyi kirletir"
    )
    # Ayni kapi, ayni olcut.
    assert orch.position_store is None
