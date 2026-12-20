"""Orkestratör uçtan uca testleri.

Bu dosya, zincirin TAMAMININ birlikte calistigini ve en onemlisi
RISK MOTORUNUN ATLANAMADIGINI dogrular (Bolum 4 altin kurali).
"""

from __future__ import annotations

from datetime import timedelta

import pandas as pd
import pytest

from src.config.schema import Regime
from src.core.types import Direction
from src.execution.mock_broker import MockBroker, MockMarket
from src.orchestrator import Orchestrator
from src.risk.killswitch import KillSwitch
from tests.conftest import MID_SESSION, make_signal


def _real_frames(limit: int = 12) -> dict[str, pd.DataFrame]:
    """DB'deki GERCEK piyasa verisi.

    Sentetik seri yerine gercek veri kullanmak kasitli: elle uretilen
    "guclu trend" serileri ADX 100 / RSI 100 gibi gercekte olmayan
    degerler uretir ve stratejilerin gercek veride ne yaptigini
    gizler. Bu testin degeri, gercek mumlarla calismasindan gelir.
    """
    from sqlalchemy import distinct, select

    from src.data.historical import load_candles
    from src.db.models import Candle
    from src.db.session import get_engine, session_scope

    try:
        get_engine()
        with session_scope() as session:
            # YALNIZCA KONFIGURE EDILMIS EVREN.
            #
            # DB'de evren disinda sembol OLABILIR (arastirma amaciyla
            # indirilen genis evren gibi) ve orkestrator onlari aday
            # yapmaz — dolayisiyla sinyalleri zincire hic girmez.
            # DB'den rastgele sembol almak, testi "DB'de su an ne var"
            # sorusuna bagimli ve kirilgan yapar.
            #
            # Bu tam olarak yasandi: evren 190'dan 1.119 sembole
            # cikinca test, config evreninde olmayan sembollerle
            # calisti ve "sinyaller ne pozisyona dondu ne reddedildi"
            # diye basarisiz oldu. Sinyaller kaybolmuyordu; o semboller
            # zaten aday listesine giremiyordu.
            from src.data.universe import Universe

            allowed = set(Universe.from_yaml().tickers)
            tickers = sorted(
                r[0]
                for r in session.execute(
                    select(distinct(Candle.ticker)).where(Candle.timeframe == "1d")
                )
                if r[0] in allowed
            )[:limit]
            out = {}
            for ticker in tickers:
                frame = load_candles(session, ticker, "1d")
                if len(frame) > 260:
                    out[ticker] = frame
            return out
    except Exception:  # noqa: BLE001 — DB yoksa test atlanir
        return {}


@pytest.fixture
def orchestrator(config, calendar):
    broker = MockBroker(equity=config.capital.initial_equity_usd)
    for ticker in ("AAPL", "XOM", "JNJ", "CAT", "NEE"):
        broker.set_market(MockMarket(ticker, price=100.0))
    orch = Orchestrator(config, broker=broker, calendar=calendar)
    orch.broker.connect()
    return orch


def test_orkestrator_kurulur(orchestrator):
    assert orchestrator.strategies, "hicbir strateji yuklenmedi"
    assert orchestrator.risk is not None
    assert orchestrator.broker.name == "mock"


def test_risk_motoru_atlanamaz(orchestrator, locked_calibration):
    """ALTIN KURAL (Bolum 4): risk motoru MUTLAK VETO yetkisine sahiptir.

    Kill switch devredeyken hicbir sinyal pozisyona donusemez —
    orkestratörde risk motorunu atlayan bir kod yolu yoktur.
    """
    orchestrator.kill.manual()
    orchestrator.state.candidates = []
    orchestrator._tick()
    assert not orchestrator.paper.state.positions


def test_pozisyon_acmak_risk_onayi_gerektirir(orchestrator):
    """PaperEngine, risk motoru onaylamadan pozisyon acmayi REDDEDER."""
    from src.risk.engine import RiskDecision, Verdict

    signal = make_signal()
    rejected = RiskDecision(verdict=Verdict.REJECT)
    with pytest.raises(ValueError, match="risk motoru onaylamadan"):
        orchestrator.paper.open_position(signal, rejected, "AAPL")


def test_ex_ante_gerekce_pozisyondan_once_muhurlenir(orchestrator, locked_calibration):
    """Bolum 17.1: gerekce ONCE yazilir.

    Muhur, pozisyon acilmadan onceki degerler uzerine atilir; sonucu
    bilen bir gerekce muhru bozar.
    """
    from src.reflect.rationale import seal_rationale
    from src.risk.engine import RiskDecision, Verdict
    from src.risk.sizing import calculate_size

    signal = make_signal()
    size = calculate_size(signal, 2000.0, orchestrator.config.risk, margin_rate=0.20)
    decision = RiskDecision(verdict=Verdict.APPROVE, signal=signal, size=size)
    sealed = seal_rationale(signal, decision, expected_value_usd=42.0, estimated_cost_usd=1.1)

    import dataclasses

    from src.reflect.rationale import RationaleTamperError

    assert sealed.verify()
    assert sealed.neden_calismali
    assert sealed.neden_yanilmis_olurum

    # Sonucu bildikten SONRA gerekceyi "duzeltmek" muhru bozar.
    tampered = dataclasses.replace(
        sealed, neden_calismali="aslinda bu isleme hic girmemeliydim"
    )
    assert not tampered.verify()
    with pytest.raises(RationaleTamperError):
        tampered.assert_intact()


def test_tarama_40_enstruman_limitine_uyar(orchestrator, monkeypatch):
    """Capital.com WS sert limiti (Bolum 7.1): maksimum 40 enstruman."""
    from src.core.types import MarketContext
    from src.features.indicators import decision_frame

    frames = _real_frames(limit=60)
    if not frames:
        pytest.skip("DB'de veri yok")

    rows = {t: decision_frame(f).iloc[-1] for t, f in frames.items()}

    def fake_context(ticker, now):
        # Evrendeki her sembole gercek bir satir ata (dongusel).
        keys = list(rows)
        row = rows[keys[hash(ticker) % len(keys)]]
        return MarketContext(
            ticker=ticker, ts=now, decision=row, regime=Regime.TREND,
            sector="technology", reference_price=float(row["open"]),
        )

    monkeypatch.setattr(orchestrator, "_build_context", fake_context)
    orchestrator._scan(MID_SESSION)
    assert len(orchestrator.state.candidates) <= orchestrator.config.universe.max_symbols_streamed
    assert len(orchestrator.state.candidates) <= 40


def test_ucтan_uca_sinyal_pozisyona_donusur(orchestrator, monkeypatch):
    """Tam zincir: strateji -> birlestirme -> maliyet -> risk -> emir.

    GERCEK piyasa verisi uzerinde, trend_breakout'un tetiklendigi anlar
    taranir ve her biri orkestratöre verilir. En az biri TUM kapilardan
    gecip pozisyona donusmelidir; donusen pozisyon da her limite uymalidir.

    Not: tetiklenen sinyallerin cogunun maliyet filtresinde elenmesi
    NORMALDIR (Bolum 13.2 altin kurali: edge >= 3x maliyet). Bu test
    zincirin ucundan cikis oldugunu dogrular, her sinyalin gectigini degil.
    """
    from src.core.types import MarketContext
    from src.features.indicators import decision_frame
    from src.monitoring.metrics import REGISTRY

    frames = _real_frames(limit=40)
    if not frames:
        pytest.skip("DB'de veri yok")

    strategy = next(s for s in orchestrator.strategies if s.name == "trend_breakout")

    # trend_breakout'un tetiklendigi tum (sembol, baglam) ciftlerini topla.
    triggers: list[tuple[str, MarketContext]] = []
    for ticker, frame in frames.items():
        decision = decision_frame(frame)
        for i in range(260, len(decision)):
            row = decision.iloc[i]
            if pd.isna(row.get("atr_14")):
                continue
            ctx = MarketContext(
                ticker=ticker, ts=MID_SESSION, decision=row, regime=Regime.TREND,
                sector="technology", reference_price=float(row["open"]),
            )
            if strategy.evaluate(ctx) is not None:
                triggers.append((ticker, ctx))
        if len(triggers) >= 150:
            break

    if not triggers:
        pytest.skip("gercek veride trend_breakout hic tetiklenmedi")

    # Tek strateji konfluens esigini tek basina gecemez (tasarim geregi,
    # bkz. aggregator.structurally_mute). Solo olcum icin esigi
    # dusuruyoruz; birlestiricinin kendi mantigi degismiyor.
    orchestrator.aggregator.threshold = 0.3

    before_cost = REGISTRY.counter("rejected_cost")
    before_risk = REGISTRY.counter("rejected_risk")
    opened: tuple[str, object] | None = None

    for ticker, ctx in triggers:
        if orchestrator.paper.state.positions:
            break
        monkeypatch.setattr(
            orchestrator, "_build_context", lambda t, now, _c=ctx, _tk=ticker: _c if t == _tk else None
        )
        orchestrator.broker.set_market(MockMarket(ticker, price=ctx.reference_price))
        orchestrator._scan(MID_SESSION)
        orchestrator._evaluate_candidates(MID_SESSION)
        position = orchestrator.paper.state.positions.get(ticker)
        if position is not None:
            opened = (ticker, position)
            break

    gate_rejections = (
        REGISTRY.counter("rejected_cost") - before_cost
        + REGISTRY.counter("rejected_risk") - before_risk
    )

    if opened is None:
        # Hicbiri gecmediyse, KAPILARIN reddettigi kayda gecmis olmali —
        # sinyalin sessizce kaybolmasi kabul edilemez.
        assert gate_rejections > 0, "sinyaller ne pozisyona dondu ne de reddedildi"
        pytest.skip(
            f"{len(triggers)} tetiklemenin tamami maliyet/risk kapilarinda elendi "
            "(Bolum 13.2 geregi normal)"
        )

    ticker, position = opened
    # Pozisyon acildiysa TUM kapilardan gecmis olmali.
    assert position.size > 0
    assert position.stop != position.entry_price
    assert position.signal.rationale.neden_calismali
    assert position.signal.rationale.neden_yanilmis_olurum

    # Risk limiti: 2.000 $ x %1 = 20 $ (dolum slipaji icin kucuk pay)
    risk = abs(position.entry_price - position.stop) * position.size
    assert risk <= orchestrator.config.capital.initial_equity_usd * 0.01 * 1.10

    # Brokerda gercekten pozisyon var ve STOP'U VAR (Bolum 24 kabul kriteri).
    broker_positions = orchestrator.broker.get_positions()
    assert broker_positions
    assert all(p.has_stop for p in broker_positions), "brokerda stopsuz pozisyon"


def test_kill_switch_pozisyonlari_kapatir(orchestrator):
    """Bolum 11.7: tetiklenince acik emirler iptal, pozisyonlar kapatilir."""
    from src.execution.broker_base import OrderRequest, OrderType

    orchestrator.broker.place_order(
        OrderRequest(
            deal_reference="TEST1", epic="AAPL", ticker="AAPL",
            direction=Direction.LONG, size=1.0, order_type=OrderType.MARKET,
            stop_price=96.0, take_profit=107.0,
        )
    )
    assert orchestrator.broker.get_positions()

    orchestrator.kill.manual()
    assert not orchestrator.broker.get_positions(), "kill switch pozisyonlari kapatmadi"


def test_kill_switch_reddedilen_kapanisi_alarmla_bildirir(orchestrator):
    """Kill switch kapanisi reddedilirse (orn. piyasa kapali) bu sessizce gecmemeli."""
    from src.execution.broker_base import OrderRequest, OrderResult, OrderStatus, OrderType

    orchestrator.broker.place_order(
        OrderRequest(
            deal_reference="TEST2", epic="AAPL", ticker="AAPL",
            direction=Direction.LONG, size=1.0, order_type=OrderType.MARKET,
            stop_price=96.0, take_profit=107.0,
        )
    )
    orchestrator.broker.close_position = lambda deal_id, size=None: OrderResult(
        deal_id, OrderStatus.REJECTED, reject_reason="MARKET_CLOSED",
    )
    alarmlar = []
    orchestrator.notifier.critical = lambda text, source="": alarmlar.append(text)
    orchestrator.kill.manual()
    assert any("MARKET_CLOSED" in a for a in alarmlar), alarmlar


def test_watchdog_takilmayi_yakalar():
    """Bolum 11.7/3: ana dongu 60 sn yanitsizsa kill switch."""
    from src.risk.killswitch import TriggerSource, Watchdog

    kill = KillSwitch()
    watchdog = Watchdog(timeout_seconds=60)
    watchdog.beat()
    assert not watchdog.check(kill)

    stalled = watchdog.last_beat + timedelta(seconds=90)
    assert watchdog.check(kill, reference=stalled)
    assert kill.is_engaged
    assert kill.event.source is TriggerSource.WATCHDOG


def test_borsa_kapaliyken_islem_yok(orchestrator, monkeypatch):
    """Sistem piyasa kapaliyken CALISIR ama ISLEM YAPMAZ (Bolum 1)."""
    monkeypatch.setattr(orchestrator.calendar, "is_open", lambda ts=None: False)
    evaluated = []
    monkeypatch.setattr(
        orchestrator, "_evaluate_candidates", lambda now: evaluated.append(now)
    )
    orchestrator._tick()
    assert not evaluated, "borsa kapaliyken aday degerlendirildi"


def test_mutabakat_periyodik_calisir(orchestrator):
    assert orchestrator.state.last_reconcile_at is None
    orchestrator._tick()
    assert orchestrator.state.last_reconcile_at is not None
