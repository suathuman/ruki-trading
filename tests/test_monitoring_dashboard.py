"""Streamlit dashboard testleri (streamlit.testing AppTest, sunucu/port yok).

Dashboard bir modul degil SCRIPT'tir: her calistirmada bastan yurutulur,
bu yuzden `AlertLog()` import aninda degil calistirma aninda olusur ve
conftest'teki autouse `RUKI_ALERT_LOG` yonlendirmesi onu kapsar
(testte dogrulanir). Streamlit cache'leri surec icinde kalicidir; her
testten once temizlenir.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

st_testing = pytest.importorskip("streamlit.testing.v1")

from src.db.models import Direction, EquityPoint, Trade  # noqa: E402
from src.db.session import create_all, get_engine, get_session_factory, reset_engine  # noqa: E402
from src.monitoring.alerts import AlertLog  # noqa: E402

DASHBOARD = Path(__file__).resolve().parents[1] / "src" / "monitoring" / "dashboard.py"
SECRET = "S3CR3T-TOKEN-DO-NOT-LEAK"
T0 = datetime(2026, 3, 2, 15, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    import streamlit as st

    import src.shadow.store as shadow_store

    st.cache_data.clear()
    st.cache_resource.clear()
    monkeypatch.setattr(shadow_store, "DEFAULT_PATH", tmp_path / "shadow.jsonl")
    monkeypatch.setenv("CAPITAL_API_KEY", SECRET)
    monkeypatch.setenv("POSTGRES_PASSWORD", SECRET)
    yield
    st.cache_data.clear()
    st.cache_resource.clear()
    reset_engine()


@pytest.fixture
def db(tmp_path):
    reset_engine()
    engine = get_engine(f"sqlite:///{tmp_path / 'ruki.db'}")
    create_all(engine)
    session = get_session_factory()()
    yield session
    session.close()
    reset_engine()


def _trade(ref, pnl=None, close=True, **kw):
    base = {
        "deal_reference": ref,
        "timestamp_open": T0,
        "ticker": "AAPL",
        "direction": Direction.LONG,
        "entry_price": 100.0,
        "size": 5.0,
        "stop": 95.0,
        "target": 110.0,
        "neden_calismali": "ex-ante neden",
        "neden_yanilmis_olurum": "ex-ante risk",
        "beklenen_deger_usd": 10.0,
        "tahmini_maliyet_usd": 1.0,
        "guven_skoru": 0.6,
        "confluence_score": 0.7,
        "regime": "trend",
        "equity_at_open": 2000.0,
        "leverage_used": 1.0,
        "drawdown_at_open": 0.0,
        "environment": "paper",
        "strategy_versions": {"s": "1"},
    }
    if close:
        base.update(timestamp_close=T0 + timedelta(days=1), exit_price=110.0, pnl_usd=pnl)
    base.update(kw)
    return Trade(**base)


def _run():
    at = st_testing.AppTest.from_file(str(DASHBOARD), default_timeout=30)
    at.run()
    return at


def _text(at) -> str:
    parts: list[str] = []
    for kind in (
        "markdown",
        "caption",
        "subheader",
        "title",
        "error",
        "warning",
        "info",
        "success",
        "text",
        "metric",
        "json",
        "exception",
    ):
        for el in at.get(kind):
            parts.append(str(getattr(el, "value", "")))
            parts.append(str(getattr(el, "label", "")))
    for el in at.get("arrow_data_frame"):
        parts.append(str(el.value))
    return "\n".join(parts)


def test_bos_veriyle_cokmez_ve_bos_mesajlar_gorunur(db):
    at = _run()
    assert not at.exception
    text = _text(at)
    assert "Henuz ozkaynak kaydi yok" in text
    assert "Islem kaydi yok" in text
    assert SECRET not in text


def test_tipik_veriyle_metrikler_dogru(db):
    for i, pnl in enumerate((30.0, -10.0)):
        db.add(_trade(f"c{i}", pnl=pnl, error_category=None))
    db.add(_trade("open1", close=False))
    for i, (eq, dd) in enumerate(((2000.0, 0.0), (2100.0, 0.0), (1995.0, 0.05))):
        db.add(
            EquityPoint(
                ts=T0 + timedelta(hours=i),
                equity_usd=eq,
                peak_equity_usd=2100.0,
                drawdown_pct=dd,
                environment="paper",
            )
        )
    db.commit()
    at = _run()
    assert not at.exception
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Maks drawdown"] == "%5.00"
    assert metrics["Profit factor"] == "3.00"  # 30 / 10
    assert metrics["Kapanmis islem"] == "2"
    assert metrics["Kazanma orani"] == "%50.0"
    assert metrics["Getiri"] == "%-0.25"  # 1995/2000 - 1
    # acik pozisyon ex-ante gerekcesi gorunur
    assert "ex-ante neden" in _text(at) or len(at.expander) >= 1


def test_sifir_zarar_profit_factor_999(db):
    db.add(_trade("w", pnl=10.0))
    db.commit()
    at = _run()
    assert not at.exception
    assert {m.label: m.value for m in at.metric}["Profit factor"] == "999.00"


def test_bozuk_db_cokmez_ve_sirri_sizdirmaz(monkeypatch, tmp_path):
    reset_engine()
    monkeypatch.setenv("RUKI_DATABASE_URL", f"sqlite:////nonexistent-{SECRET}/x/ruki.db")
    at = _run()
    assert not at.exception
    assert SECRET not in _text(at).replace(f"nonexistent-{SECRET}", "")


def test_tablolar_yoksa_cokmez(tmp_path):
    reset_engine()
    get_engine(f"sqlite:///{tmp_path / 'empty.db'}")  # create_all YOK
    at = _run()
    assert not at.exception
    assert "okunamadi" in _text(at)


def test_alarm_defteri_conftest_yonlendirmesiyle_izole(db, tmp_path, monkeypatch):
    """AlertLog() script calisinca olusur -> RUKI_ALERT_LOG yonlendirmesi gecerli."""
    import os

    log = AlertLog(echo=False)
    assert Path(os.environ["RUKI_ALERT_LOG"]).parent == tmp_path
    assert log.path == tmp_path / "alerts.jsonl"
    log.critical("kritik test alarmi", source="t")
    at = _run()
    assert not at.exception
    assert any("ONAYLANMAMIS KRITIK ALARM" in e.value for e in at.error)
    assert "kritik test alarmi" in _text(at)


def test_bozuk_alarm_defteri_cokmez(db, tmp_path):
    (tmp_path / "alerts.jsonl").write_text("{bozuk\n\x00\xff garbage\n", encoding="utf-8")
    at = _run()
    assert not at.exception


def test_shadow_sekmesi_bozuk_satirla_cokmez(db, tmp_path):
    good = {
        "signal_id": "a1",
        "strategy": "earnings_drift",
        "strategy_version": "1",
        "ticker": "X",
        "direction": "long",
        "recorded_at": T0.isoformat(),
        "entry_price": 100.0,
        "stop_price": 94.0,
        "target_price": 115.0,
        "confidence": 0.6,
        "max_holding_days": 5.0,
        "regime": "trend",
    }
    (tmp_path / "shadow.jsonl").write_text(
        "{kirik json\n" + json.dumps(good) + "\n", encoding="utf-8"
    )
    at = _run()
    assert not at.exception
    assert "0 / 100" in _text(at)


def test_shadow_eksik_alanli_kayit_arayuzu_dusurmez(db, tmp_path):
    # Eski beklenti: "Shadow mode verisi okunamadi" yedegi. Yeni: satir
    # store.load() icinde atlanir, hata mesaji cikmaz.
    (tmp_path / "shadow.jsonl").write_text('{"signal_id": "x"}\n', encoding="utf-8")
    at = _run()
    assert not at.exception
    assert "Shadow mode verisi okunamadi" not in _text(at)
