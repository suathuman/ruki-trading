"""Ortak test tesisatı."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from src.config.loader import load_config
from src.config.schema import Regime, RukiConfig
from src.core.types import Direction, Rationale, Signal
from src.data.calendar import MarketCalendar
from src.db.session import create_all, get_engine, reset_engine
from src.risk.blackout import BlackoutChecker
from src.risk.engine import RiskEngine
from src.risk.killswitch import KillSwitch
from src.signals.calibration import CalibrationResult, evaluate_calibration

# Seans ortasi bir an: 3 Mart 2026 Sali 16:00 UTC = 11:00 ET.
# Acilistan 90 dk sonra, kapanisa 5 saat — hicbir seans karartmasina denk gelmez.
MID_SESSION = datetime(2026, 3, 3, 16, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def isolated_alert_log(tmp_path, monkeypatch):
    """Testler GERCEK alarm defterine yazmasin.

    autouse: her teste otomatik uygulanir. Tek bir testin unutmasi
    bile uretim defterini kirletir ve o kirlilik sessizdir — kimse
    "bu alarm testten mi geldi" diye bakmaz.

    Yasandi: test kosusu sonrasi defterde uc kritik alarm gorundu,
    hicbiri gercek degildi.
    """
    monkeypatch.setenv("RUKI_ALERT_LOG", str(tmp_path / "alerts.jsonl"))


@pytest.fixture
def config() -> RukiConfig:
    return load_config(cli_env="paper", env={"RUKI_ENV": "paper"})


@pytest.fixture
def calendar() -> MarketCalendar:
    return MarketCalendar("NYSE")


@pytest.fixture
def kill_switch() -> KillSwitch:
    return KillSwitch()


@pytest.fixture
def risk_engine(config, calendar, kill_switch) -> RiskEngine:
    return RiskEngine(config, BlackoutChecker(config.blackouts, calendar), kill_switch)


@pytest.fixture
def locked_calibration() -> CalibrationResult:
    """Faz 4 gercegi: 47 islem, kalibrasyon kilitli."""
    return evaluate_calibration([0.6] * 47, [1] * 28 + [0] * 19)


@pytest.fixture
def unlocked_calibration() -> CalibrationResult:
    """Kalibrasyonu ispatlanmis sistem (Faz 5+).

    Tahminler GENIS bir bantta (0.25-0.85) ve gerceklesme onlari izliyor.
    Bant genisligi sart: dar bantta toplanan tahminler (hepsi ~0.6)
    taban orandan daha iyi bilgi tasimaz ve Brier referansi gecilemez —
    bu, kalibrasyon kontrolunun DOGRU davranisidir, fixture'in bunu
    atlatmasi degil ayirt edici tahmin uretmesi gerekir.
    """
    import random

    rng = random.Random(11)
    preds, outs = [], []
    for _ in range(600):
        p = rng.choice([0.25, 0.35, 0.5, 0.65, 0.75, 0.85])
        preds.append(p)
        outs.append(1 if rng.random() < p else 0)
    return evaluate_calibration(preds, outs)


def make_signal(
    ticker: str = "AAPL",
    direction: Direction = Direction.LONG,
    entry: float = 100.0,
    stop: float | None = None,
    target: float | None = None,
    confidence: float = 0.7,
    strategy: str = "trend_breakout",
    ts: datetime | None = None,
    regime: Regime = Regime.TREND,
    atr: float = 2.0,
) -> Signal:
    """Gecerli bir test sinyali."""
    sign = direction.sign
    stop = stop if stop is not None else entry - sign * 3.5
    target = target if target is not None else entry + sign * 7.0
    return Signal(
        ticker=ticker,
        direction=direction,
        entry_price=entry,
        stop_price=stop,
        target_price=target,
        confidence=confidence,
        strategy=strategy,
        strategy_version="1.0.0",
        rationale=Rationale("test gerekcesi", "test karsi gerekcesi"),
        ts=ts or MID_SESSION,
        regime=regime,
        features={"atr": atr},
    )


@pytest.fixture
def signal() -> Signal:
    return make_signal()


@pytest.fixture
def db_engine():
    """SQLite in-memory DB. Postgres ile ayni modeller."""
    reset_engine()
    engine = get_engine("sqlite:///:memory:")
    create_all(engine)
    yield engine
    reset_engine()


@pytest.fixture
def db_session(db_engine):
    from src.db.session import get_session_factory

    session = get_session_factory()()
    yield session
    session.close()


@pytest.fixture(autouse=True)
def isolated_control_state(tmp_path, monkeypatch):
    """Testler GERCEK kontrol durum dosyasini (data/control_state.json) okumasin/yazmasin."""
    monkeypatch.setenv("RUKI_CONTROL_STATE", str(tmp_path / "control_state.json"))


@pytest.fixture(autouse=True)
def isolated_risk_state(tmp_path, monkeypatch):
    """Testler GERCEK risk durum dosyasini (data/risk_state.json) okumasin/yazmasin."""
    monkeypatch.setenv("RUKI_RISK_STATE", str(tmp_path / "risk_state.json"))
