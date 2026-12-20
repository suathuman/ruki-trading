"""Her islem kapanista SINIFLANDIRILIR — ama tek islem ders degildir.

KULLANICI TALEBI: "her alim satimdan sonra kendine analiz yapsin,
neyi iyi yapti neden hata yapti, sonra kendini gelistirsin."

ILK IKISI YAPILIR, UCUNCUSU KASITLI YAPILMAZ.

  Bolum 17.6: "Ruki'nin kendi islemlerinden cikardigi ders,
  YouTube'dan cikardigi ders kadar supheyle karsilanir."

  `single_trade_influence: 0` bir ihtiyat degil ARITMETIK: olculen
  kazanma orani %51.2, yani her iki islemden biri zaten kaybediyor.
  Tek kaybi "hata" sayip ayar degistirmek, gurultuye gore ayar
  degistirmektir — ve gurultu her seferinde baska yone isaret eder.

  Degisiklik kapisi 30 kapanmis islemdir ve o kapiyi `reflect` acar.
"""

from __future__ import annotations

import pytest

from src.backtest.metrics import TradeRecord
from src.reflect.taxonomy import ClassificationInputs, ErrorCategory, classify


def _kayit(pnl: float, **kw) -> TradeRecord:  # noqa: ANN003
    varsayilan = dict(
        ticker="AAPL", strategy="earnings_drift", regime="trend", direction="long",
        pnl_usd=pnl, entry_price=100.0, exit_price=100.0 + pnl, size=1.0,
        holding_days=5.0, cost_usd=1.0, spread_usd=0.5, exit_reason="time",
    )
    varsayilan.update(kw)
    return TradeRecord(**varsayilan)


def test_kar_eden_islem_E_olarak_isaretlenir():
    """Kazanan islem 'hata' degildir — siniflandirma kayiplar icindir."""
    c = classify(ClassificationInputs(trade=_kayit(+40.51)))
    assert c.category is ErrorCategory.E
    assert "kar etti" in c.rationale


def test_kismi_dolum_YURUTMEYE_yazilir():
    """C: planlanan pozisyonun tamami alinamadi — strateji suclu degil."""
    c = classify(ClassificationInputs(trade=_kayit(-11.40), was_partial_fill=True))
    assert c.category is ErrorCategory.C


def test_asiri_slipaj_YURUTMEYE_yazilir():
    """Slipaj modelin 1.5 katini asarsa suclu yurutmedir, strateji degil."""
    c = classify(ClassificationInputs(
        trade=_kayit(-11.40), realized_slippage_usd=10.0, modeled_slippage_usd=2.0,
    ))
    assert c.category is ErrorCategory.C


def test_STRATEJI_MANTIGI_tek_islemle_suclanmaz():
    """A kategorisi tek islemden ATANMAZ — en kritik kural.

    Tek bir kayiptan 'strateji yanlis' sonucu cikarmak, Bolum 17.6'nin
    yasakladigi seyin ta kendisidir. A ancak kumeleme analizinde bir
    ORUNTU gorulurse atanir (clustering.py).
    """
    # Hicbir olculebilir sebep yok: temiz dolum, normal slipaj,
    # dogru rejim, dogru boyut — sadece kaybetti.
    c = classify(ClassificationInputs(
        trade=_kayit(-11.40),
        realized_slippage_usd=1.0, modeled_slippage_usd=1.0,
        was_partial_fill=False,
        regime_at_entry="trend", strategy_active_regimes={"trend"},
        risk_pct_used=0.05, risk_pct_limit=0.05,
    ))
    assert c.category is not ErrorCategory.A, (
        "tek islemden strateji mantigi suclandi — bu, gurultuye gore "
        "ayar degistirmenin baslangicidir"
    )
    assert c.category is ErrorCategory.E


def test_analiz_kancasi_kapanista_CAGRILIR(config):  # noqa: ANN001
    """Ucdan uca: motor kapanista kancayi cagirmali.

    Kanca pozisyon bellekten SILINMEDEN once cagrilmali — analiz
    giris baglamini (slipaj, kismi dolum, risk karari) okur ve o
    bilgi silindikten sonra geri gelmez.
    """
    from src.backtest.paper_engine import PaperEngine
    from src.execution.mock_broker import MockBroker, MockMarket
    from src.execution.order_manager import OrderManager, OrderManagerConfig, OrderType
    from src.risk.engine import RiskDecision, Verdict
    from src.risk.sizing import calculate_size
    from tests.conftest import make_signal

    broker = MockBroker(equity=config.capital.initial_equity_usd)
    broker.set_market(MockMarket("AAPL", price=100.0))
    broker.connect()
    orders = OrderManager(broker, OrderManagerConfig(
        max_retries=config.execution.max_order_retries,
        marketable_limit_offset_pct=config.execution.marketable_limit_offset_pct,
        bracket_required=config.execution.bracket_required,
        order_type=OrderType(config.execution.order_type),
    ))

    gorulen: list = []
    eng = PaperEngine(
        config, broker, orders,
        on_trade_closed=lambda poz, kayit: gorulen.append((poz.signal.ticker, kayit.pnl_usd)),
    )

    signal = make_signal(ticker="AAPL", entry=100.0)
    size = calculate_size(signal, 2000.0, config.risk, margin_rate=0.20)
    eng.open_position(signal, RiskDecision(verdict=Verdict.APPROVE, signal=signal, size=size), "AAPL")
    eng.close_position("AAPL", reason="time")

    assert gorulen, "kapanis kancasi cagrilmadi — hicbir islem analiz edilmez"
    assert gorulen[0][0] == "AAPL"


def test_kanca_patlarsa_ISLEM_bozulmaz(config):  # noqa: ANN001
    """Analiz hatasi, kapanmis bir pozisyonu yerelde acik birakmamali.

    Birakirsa mutabakat uyusmazligi uretir ve sistem duraklar — analiz
    gibi ikincil bir isin, islem yolunu dusurmesi kabul edilemez.
    """
    from src.backtest.paper_engine import PaperEngine
    from src.execution.mock_broker import MockBroker, MockMarket
    from src.execution.order_manager import OrderManager, OrderManagerConfig, OrderType
    from src.risk.engine import RiskDecision, Verdict
    from src.risk.sizing import calculate_size
    from tests.conftest import make_signal

    broker = MockBroker(equity=config.capital.initial_equity_usd)
    broker.set_market(MockMarket("AAPL", price=100.0))
    broker.connect()
    orders = OrderManager(broker, OrderManagerConfig(
        max_retries=config.execution.max_order_retries,
        marketable_limit_offset_pct=config.execution.marketable_limit_offset_pct,
        bracket_required=config.execution.bracket_required,
        order_type=OrderType(config.execution.order_type),
    ))

    def _patla(_poz, _kayit):  # noqa: ANN001, ANN202
        raise RuntimeError("analiz dustu")

    eng = PaperEngine(config, broker, orders, on_trade_closed=_patla)
    signal = make_signal(ticker="AAPL", entry=100.0)
    size = calculate_size(signal, 2000.0, config.risk, margin_rate=0.20)
    eng.open_position(signal, RiskDecision(verdict=Verdict.APPROVE, signal=signal, size=size), "AAPL")

    kayit = eng.close_position("AAPL", reason="time")

    assert kayit is not None, "analiz patlayinca kapanis da dustu"
    assert "AAPL" not in eng.state.positions, "pozisyon yerelde acik kaldi"
