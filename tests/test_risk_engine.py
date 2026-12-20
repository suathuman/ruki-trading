"""RISK MOTORU TESTLERI — projenin en kritik test dosyasi.

Faz 2 kapisi (Bolum 22): "Property-based testlerle 'risk motoru hicbir
girdi kombinasyonunda limitin ustunde pozisyon actirmaz' ispati."

Buradaki property testleri hypothesis ile binlerce girdi kombinasyonu
uretir. Ornek tabanli testler yazarin dusundugu durumlari kontrol eder;
property testleri yazarin DUSUNMEDIGI durumlari bulur. Risk motorunda
kritik olan ikincisidir.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from src.config.schema import Regime
from src.core.types import Direction
from src.features.relative import CorrelationSnapshot
from src.risk.engine import RejectCode, RiskEngine, Verdict
from src.risk.killswitch import KillSwitch, TriggerSource
from src.risk.limits import OpenPosition, PortfolioState
from tests.conftest import MID_SESSION, make_signal

# Property testleri yavas; makul bir ornek sayisi ve DB fixture'i yok.
PROPERTY_SETTINGS = settings(
    max_examples=250,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)


# ---------------------------------------------------------------------------
# 1. TEMEL DAVRANIS
# ---------------------------------------------------------------------------


def test_temiz_durumda_onay_verir(risk_engine, signal, locked_calibration):
    state = PortfolioState(equity=2000, peak_equity=2000, as_of=MID_SESSION)
    d = risk_engine.evaluate(signal, state, locked_calibration, sector="technology", margin_rate=0.20)
    assert d.approved
    assert d.size is not None and d.size.size > 0


def test_risk_tam_yuzde_bir(risk_engine, signal, locked_calibration):
    """2.000 $ x %1 = 20 $. Bolum 3.2'nin secilmis degeri."""
    state = PortfolioState(equity=2000, peak_equity=2000, as_of=MID_SESSION)
    d = risk_engine.evaluate(signal, state, locked_calibration, sector="technology", margin_rate=0.20)
    assert d.approved
    assert d.size.risk_usd == pytest.approx(20.0, abs=0.01)


# ---------------------------------------------------------------------------
# 2. PROPERTY: HICBIR ONAY LIMIT ASAMAZ
# ---------------------------------------------------------------------------


@PROPERTY_SETTINGS
@given(
    equity=st.floats(min_value=100.0, max_value=100_000.0, allow_nan=False),
    entry=st.floats(min_value=5.0, max_value=500.0, allow_nan=False),
    stop_pct=st.floats(min_value=0.006, max_value=0.30, allow_nan=False),
    target_mult=st.floats(min_value=1.1, max_value=6.0, allow_nan=False),
    confidence=st.floats(min_value=0.0, max_value=1.0, allow_nan=False),
    margin_rate=st.floats(min_value=0.05, max_value=1.0, allow_nan=False),
    n_positions=st.integers(min_value=0, max_value=3),
    drawdown=st.floats(min_value=0.0, max_value=0.09, allow_nan=False),
    direction=st.sampled_from([Direction.LONG, Direction.SHORT]),
    regime_mult=st.floats(min_value=0.1, max_value=1.0, allow_nan=False),
)
def test_property_onaylanan_pozisyon_hicbir_limiti_asmaz(
    risk_engine: RiskEngine,
    locked_calibration,
    equity, entry, stop_pct, target_mult, confidence, margin_rate,
    n_positions, drawdown, direction, regime_mult,
):
    """ISPAT: motor ONAY verdiyse, ortaya cikan pozisyon HICBIR sert
    limiti asmaz. Bu, Faz 2 kapisinin tam metnidir."""
    cfg = risk_engine.cfg
    sign = direction.sign
    stop = entry - sign * entry * stop_pct
    target = entry + sign * entry * stop_pct * target_mult
    assume(stop > 0 and target > 0)

    signal = make_signal(
        direction=direction, entry=entry, stop=stop, target=target,
        confidence=confidence, regime=Regime.TREND,
    )

    peak = equity / (1 - drawdown) if drawdown < 1 else equity
    positions = [
        OpenPosition(
            ticker=f"SYM{i}", direction=Direction.LONG, size=1.0,
            entry_price=entry, stop_price=entry * 0.97, sector=f"sector_{i}",
            opened_at=MID_SESSION, margin_rate=margin_rate,
        )
        for i in range(n_positions)
    ]
    state = PortfolioState(
        equity=equity, peak_equity=peak, positions=positions, as_of=MID_SESSION
    )

    d = risk_engine.evaluate(
        signal, state, locked_calibration, sector="technology",
        margin_rate=margin_rate, regime_multiplier=regime_mult,
    )

    if d.verdict is not Verdict.APPROVE:
        return  # red her zaman guvenlidir

    size = d.size
    assert size is not None and size.size > 0

    # --- 1. islem basina risk ---
    risk_limit = equity * cfg.risk_per_trade_pct
    assert size.risk_usd <= risk_limit * (1 + 1e-6), (
        f"islem riski {size.risk_usd} > limit {risk_limit}"
    )

    # --- 2. eszamanli pozisyon sayisi ---
    assert state.open_count + 1 <= cfg.max_concurrent_positions

    # --- 3. brut kaldirac ---
    gross = (state.gross_notional + size.notional_usd) / equity
    assert gross <= risk_engine.leverage.ladder.current_cap * (1 + 1e-6), (
        f"brut kaldirac {gross} > tavan"
    )

    # --- 4. broker marji ---
    margin_pct = (state.margin_used + size.margin_required_usd) / equity
    assert margin_pct <= cfg.max_margin_used_pct * (1 + 1e-6), (
        f"marj {margin_pct} > limit {cfg.max_margin_used_pct}"
    )

    # --- 5. stop kaskadi drawdown limitini asmaz ---
    total_risk = state.total_risk_at_stops() + size.risk_usd
    cascade_dd = (peak - (equity - total_risk)) / peak
    assert cascade_dd <= cfg.max_drawdown_pct + 1e-6

    # --- 6. pozitif ve sonlu boyut ---
    assert size.size > 0 and size.notional_usd > 0
    assert size.size == size.size  # NaN degil


@PROPERTY_SETTINGS
@given(
    equity=st.floats(min_value=500.0, max_value=50_000.0),
    daily_loss_pct=st.floats(min_value=0.0, max_value=0.5),
    weekly_loss_pct=st.floats(min_value=0.0, max_value=0.5),
    drawdown=st.floats(min_value=0.0, max_value=0.9),
    trades_this_week=st.integers(min_value=0, max_value=50),
)
def test_property_hesap_kapaliysa_asla_onay_yok(
    risk_engine, locked_calibration, equity, daily_loss_pct, weekly_loss_pct, drawdown, trades_this_week
):
    """ISPAT: gunluk/haftalik zarar, drawdown veya haftalik islem limiti
    asilmissa motor ASLA onay vermez — sinyal ne kadar iyi olursa olsun."""
    cfg = risk_engine.cfg
    peak = equity / (1 - drawdown) if drawdown < 1 else equity
    state = PortfolioState(
        equity=equity, peak_equity=peak,
        realized_pnl_today=-equity * daily_loss_pct,
        realized_pnl_week=-equity * weekly_loss_pct,
        trades_this_week=trades_this_week,
        as_of=MID_SESSION,
    )
    account_closed = (
        daily_loss_pct >= cfg.max_daily_loss_pct
        or weekly_loss_pct >= cfg.max_weekly_loss_pct
        or drawdown >= cfg.max_drawdown_pct
        or trades_this_week >= cfg.max_trades_per_week
    )
    # Mukemmel bir sinyal: guven 1.0, genis hedef.
    d = risk_engine.evaluate(
        make_signal(confidence=1.0), state, locked_calibration,
        sector="technology", margin_rate=0.20,
    )
    if account_closed:
        assert not d.approved, "hesap kapaliyken onay verildi"
        assert d.reject_code in (RejectCode.ACCOUNT_LIMIT, RejectCode.LEVERAGE_BLOCKED)


@PROPERTY_SETTINGS
@given(confidence=st.floats(min_value=0.0, max_value=1.0))
def test_property_kalibrasyon_kilitliyken_guven_kaldiraci_etkilemez(
    risk_engine, locked_calibration, confidence
):
    """ISPAT (Bolum 12.3a): n < 200 iken guven skoru kaldiraca HIC dokunmaz.

    Kalibre olmayan guven, kaldiraca baglanacak en tehlikeli degiskendir.
    """
    state = PortfolioState(equity=2000, peak_equity=2000, as_of=MID_SESSION)
    d = risk_engine.evaluate(
        make_signal(confidence=confidence), state, locked_calibration,
        sector="technology", margin_rate=0.20,
    )
    assert d.leverage is not None
    assert d.leverage.calibration_locked is True
    assert d.leverage.confidence_multiplier == 1.0, (
        f"guven {confidence} kaldiraci {d.leverage.confidence_multiplier} yapti — kilit delinmis"
    )


@PROPERTY_SETTINGS
@given(
    drawdown=st.floats(min_value=0.0, max_value=0.99),
    confidence=st.floats(min_value=0.0, max_value=1.0),
    vol=st.floats(min_value=0.01, max_value=2.0),
)
def test_property_kaldirac_asla_faz_tavanini_asmaz(
    risk_engine, unlocked_calibration, drawdown, confidence, vol
):
    """ISPAT (Bolum 12.5): kalibrasyon ACIK olsa bile kaldirac faz
    tavanini asamaz. Bu, Faz 4'un 'kaldirac kapali' garantisidir."""
    lev = risk_engine.leverage.compute(confidence, unlocked_calibration, drawdown, vol)
    assert lev.leverage <= risk_engine.leverage.ladder.current_cap + 1e-9
    assert lev.leverage >= 0.0


@PROPERTY_SETTINGS
@given(
    dd_a=st.floats(min_value=0.0, max_value=0.5),
    dd_b=st.floats(min_value=0.0, max_value=0.5),
)
def test_property_drawdown_carpani_monoton_azalir(risk_engine, unlocked_calibration, dd_a, dd_b):
    """ISPAT (Bolum 12.3c): circir SADECE asagi ceker. Daha buyuk
    drawdown asla daha buyuk kaldirac uretemez."""
    lo, hi = sorted((dd_a, dd_b))
    a = risk_engine.leverage.compute(0.7, unlocked_calibration, lo, 0.15)
    b = risk_engine.leverage.compute(0.7, unlocked_calibration, hi, 0.15)
    assert b.drawdown_multiplier <= a.drawdown_multiplier + 1e-12
    assert b.leverage <= a.leverage + 1e-9


# ---------------------------------------------------------------------------
# 3. KAPI KAPI DAVRANIS
# ---------------------------------------------------------------------------


def test_kill_switch_her_seyi_durdurur(config, calendar, signal, locked_calibration):
    from src.risk.blackout import BlackoutChecker

    kill = KillSwitch()
    kill.manual()
    engine = RiskEngine(config, BlackoutChecker(config.blackouts, calendar), kill)
    state = PortfolioState(equity=2000, peak_equity=2000, as_of=MID_SESSION)
    d = engine.evaluate(signal, state, locked_calibration, sector="technology")
    assert not d.approved
    assert d.reject_code is RejectCode.KILLSWITCH


def test_pause_yeni_pozisyonu_engeller_ama_kill_degil(risk_engine, signal, locked_calibration):
    risk_engine.kill.pause()
    state = PortfolioState(equity=2000, peak_equity=2000, as_of=MID_SESSION)
    d = risk_engine.evaluate(signal, state, locked_calibration, sector="technology")
    assert d.reject_code is RejectCode.PAUSED
    assert not risk_engine.kill.is_engaged


def test_kill_switch_devredeyken_resume_etkisiz(kill_switch):
    kill_switch.manual()
    kill_switch.resume()
    assert kill_switch.is_engaged, "resume kill switch'i kaldirdi — olmamali"


def test_kill_switch_reset_operator_notu_ister(kill_switch):
    kill_switch.manual()
    with pytest.raises(ValueError, match="operator notu"):
        kill_switch.reset("")
    kill_switch.reset("feed baglantisi duzeltildi, mutabakat temiz")
    assert not kill_switch.is_engaged


def test_ayni_sembolde_ikinci_pozisyon_reddedilir(risk_engine, signal, locked_calibration):
    state = PortfolioState(
        equity=2000, peak_equity=2000, as_of=MID_SESSION,
        positions=[OpenPosition("AAPL", Direction.LONG, 5, 100, 96.5, "technology", MID_SESSION, 0.20)],
    )
    d = risk_engine.evaluate(signal, state, locked_calibration, sector="technology", margin_rate=0.20)
    assert not d.approved
    assert d.reject_code is RejectCode.POSITION_LIMIT
    assert any("piramitleme" in r for r in d.reasons)


def test_sektor_limiti(risk_engine, locked_calibration):
    """Bolum 8.4: 5 teknoloji hissesi almak TEK islemdir."""
    positions = [
        OpenPosition(f"TECH{i}", Direction.LONG, 1, 100, 97, "technology", MID_SESSION, 0.20)
        for i in range(2)
    ]
    state = PortfolioState(equity=2000, peak_equity=2000, positions=positions, as_of=MID_SESSION)
    d = risk_engine.evaluate(
        make_signal(ticker="NVDA"), state, locked_calibration, sector="technology", margin_rate=0.20
    )
    assert not d.approved
    assert d.reject_code is RejectCode.POSITION_LIMIT


def test_yuksek_korelasyon_reddedilir(risk_engine, locked_calibration):
    import pandas as pd

    matrix = pd.DataFrame(
        [[1.0, 0.95], [0.95, 1.0]], index=["AAPL", "MSFT"], columns=["AAPL", "MSFT"]
    )
    snapshot = CorrelationSnapshot(["AAPL", "MSFT"], matrix, 60)
    state = PortfolioState(
        equity=2000, peak_equity=2000, as_of=MID_SESSION,
        positions=[OpenPosition("MSFT", Direction.LONG, 1, 100, 97, "software", MID_SESSION, 0.20)],
    )
    d = risk_engine.evaluate(
        make_signal(ticker="AAPL"), state, locked_calibration,
        sector="technology", margin_rate=0.20, correlations=snapshot,
    )
    assert not d.approved
    assert d.reject_code is RejectCode.CORRELATION


def test_kriz_rejiminde_pozisyon_yok(risk_engine, locked_calibration):
    state = PortfolioState(equity=2000, peak_equity=2000, as_of=MID_SESSION)
    d = risk_engine.evaluate(
        make_signal(regime=Regime.CRISIS), state, locked_calibration,
        sector="technology", regime_multiplier=0.0,
    )
    assert not d.approved
    assert d.reject_code is RejectCode.REGIME


def test_drawdown_limiti_kill_switch_tetikler(risk_engine):
    state = PortfolioState(equity=1800, peak_equity=2000, as_of=MID_SESSION)
    assert not risk_engine.kill.is_engaged
    risk_engine.check_account_health(state)
    assert risk_engine.kill.is_engaged
    assert risk_engine.kill.event.source is TriggerSource.AUTOMATIC


@pytest.mark.parametrize(
    "offset_minutes,beklenen",
    [(2, True), (10, False), (-1, True)],  # acilistan 2 dk, 10 dk, kapanisa 1 dk
)
def test_seans_karartmalari(risk_engine, locked_calibration, offset_minutes, beklenen):
    if offset_minutes >= 0:
        ts = MID_SESSION.replace(hour=14, minute=30) + timedelta(minutes=offset_minutes)
    else:
        ts = MID_SESSION.replace(hour=20, minute=59)
    state = PortfolioState(equity=2000, peak_equity=2000, as_of=ts)
    d = risk_engine.evaluate(
        make_signal(ts=ts), state, locked_calibration, sector="technology", margin_rate=0.20, at=ts
    )
    is_blocked = d.reject_code is RejectCode.BLACKOUT
    assert is_blocked == beklenen


def test_kazanc_karartmasi(risk_engine, calendar, locked_calibration):
    from src.data.calendar import CalendarEvent

    calendar.add_event(
        CalendarEvent(kind="earnings", name="AAPL Q1", at_utc=MID_SESSION + timedelta(days=1), ticker="AAPL")
    )
    state = PortfolioState(equity=2000, peak_equity=2000, as_of=MID_SESSION)
    d = risk_engine.evaluate(make_signal(ticker="AAPL"), state, locked_calibration, sector="technology")
    assert not d.approved
    assert d.reject_code is RejectCode.BLACKOUT
    calendar.clear_events()


def test_makro_karartmasi_tum_sembolleri_kapsar(risk_engine, calendar, locked_calibration):
    from src.data.calendar import CalendarEvent

    calendar.add_event(
        CalendarEvent(kind="macro", name="CPI", at_utc=MID_SESSION + timedelta(minutes=20))
    )
    state = PortfolioState(equity=2000, peak_equity=2000, as_of=MID_SESSION)
    for ticker in ("AAPL", "XOM", "JNJ"):
        d = risk_engine.evaluate(
            make_signal(ticker=ticker), state, locked_calibration, sector="technology"
        )
        assert d.reject_code is RejectCode.BLACKOUT, f"{ticker} makro karartmasindan kacti"
    calendar.clear_events()


def test_bayat_veri_islem_engeller(risk_engine, signal, locked_calibration):
    """Gercekten bayat kotasyon engeller — ust sinir 900 sn.

    Esik 2026-09-11'de 5 sn'den 900 sn'ye cikarildi ve sebep olculdu:
    kotasyon tabanli akista bir sembolun tick uretmemesi "fiyat
    degismedi" demektir. 5 sn o gun 189 red uretti ve sistem tek islem
    acamadi. Ayrinti: tests/test_quote_staleness.py
    """
    state = PortfolioState(equity=2000, peak_equity=2000, as_of=MID_SESSION)
    d = risk_engine.evaluate(
        signal, state, locked_calibration, sector="technology", data_age_seconds=5000.0
    )
    assert d.reject_code is RejectCode.BLACKOUT


def test_hareketsiz_sembol_artik_engellenmez(risk_engine, signal, locked_calibration):
    """ASIL DUZELTME: besleme canliysa sessiz sembol gecebilmeli."""
    state = PortfolioState(equity=2000, peak_equity=2000, as_of=MID_SESSION)
    d = risk_engine.evaluate(
        signal, state, locked_calibration, sector="technology",
        data_age_seconds=120.0,        # sembol 2 dk sessiz (olculen durum)
        feed_silence_seconds=0.5,      # besleme CANLI
    )
    assert d.reject_code is not RejectCode.BLACKOUT, (
        "canli beslemede hareketsiz sembol hala engelleniyor"
    )


def test_olu_besleme_engeller(risk_engine, signal, locked_calibration):
    """Hicbir sembolden mesaj gelmiyorsa fiyati bilmiyoruz."""
    state = PortfolioState(equity=2000, peak_equity=2000, as_of=MID_SESSION)
    d = risk_engine.evaluate(
        signal, state, locked_calibration, sector="technology",
        data_age_seconds=1.0,          # sembol sozde taze
        feed_silence_seconds=300.0,    # besleme OLU
    )
    assert d.reject_code is RejectCode.BLACKOUT


def test_min_lot_riski_asarsa_islem_yapilmaz(risk_engine, signal, locked_calibration):
    """2.000 $ sermayede broker lot kisiti gercek bir engeldir.
    Boyut YUKARI yuvarlanip limit asilmaz; islem yapilmaz."""
    state = PortfolioState(equity=2000, peak_equity=2000, as_of=MID_SESSION)
    d = risk_engine.evaluate(
        signal, state, locked_calibration, sector="technology",
        margin_rate=0.20, min_deal_size=100.0,
    )
    assert not d.approved
    assert d.reject_code is RejectCode.SIZE_NOT_VIABLE
