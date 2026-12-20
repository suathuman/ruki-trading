"""Veri tazeligi izleme testleri.

Korunan senaryo: cron sessizce basarisiz olur, uc ay sonra fark edilir.
Gunluk mumda telafi edilebilir; INTRADAY'DE KALICI KAYIP.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from src.monitoring.data_health import (
    BUDGETS,
    FreshnessBudget,
    HealthLevel,
    HealthReport,
    SourceHealth,
)
from src.utils.timeutils import now_utc


def _source(key: str, age_days: float | None, never_started: bool = False) -> SourceHealth:
    last_seen = None if age_days is None else now_utc() - timedelta(days=age_days)
    return SourceHealth(key, BUDGETS[key], last_seen, row_count=100, never_started=never_started)


# --- Tazelik seviyeleri --------------------------------------------------


def test_taze_veri_saglikli():
    assert _source("candles_1d", 1.0).level is HealthLevel.OK


def test_gecikmis_veri_uyari():
    assert _source("candles_1d", 5.0).level is HealthLevel.WARNING


def test_cok_gecikmis_veri_kritik():
    assert _source("candles_1d", 15.0).level is HealthLevel.CRITICAL


def test_intraday_butcesi_daha_siki():
    """Kayip KALICI oldugu icin intraday butcesi gunluk mumdan siki."""
    assert BUDGETS["candles_15m"].warning_days < BUDGETS["candles_1d"].warning_days
    assert BUDGETS["candles_15m"].critical_days < BUDGETS["candles_1d"].critical_days
    assert not BUDGETS["candles_15m"].is_recoverable
    assert BUDGETS["candles_1d"].is_recoverable


def test_veri_yoksa_kritik():
    assert _source("candles_1d", None).level is HealthLevel.CRITICAL


# --- "Hic baslamadi" vs "durdu" — KRITIK AYRIM --------------------------


def test_hic_baslamamis_kaynak_UYARI_kritik_degil():
    """Yeni kurulan sistemde her kaynak 'hic baslamadi'dir; bunu kritik
    saymak gercek acil durumu gurultuye gomer."""
    source = _source("shadow_signals", None, never_started=True)
    assert source.level is HealthLevel.WARNING
    assert "henuz baslamadi" in source.render()


def test_hic_baslamamis_kaynak_KALICI_KAYIP_uyarisi_ALMAZ():
    """Kaybedilecek bir sey yoksa kayip uyarisi verilmemeli."""
    source = _source("candles_15m", None, never_started=True)
    assert "KALICI KAYIP" not in source.render()


def test_DURMUS_telafi_edilemez_kaynak_kayip_uyarisi_ALIR():
    """Birikim BASLAMIS ve KESILMISSE her gecen gun kayiptir."""
    source = _source("candles_15m", 8.0)
    assert source.level is HealthLevel.CRITICAL
    assert "KALICI KAYIP" in source.render()


def test_rapor_ikisini_ayirir():
    report = HealthReport(sources=[
        _source("candles_15m", None, never_started=True),
        _source("shadow_signals", 20.0),
    ])
    assert len(report.not_started) == 1
    assert len(report.unrecoverable_at_risk) == 1
    assert report.unrecoverable_at_risk[0].key == "shadow_signals"


# --- Rapor seviyesi ------------------------------------------------------


def test_rapor_en_kotu_seviyeyi_alir():
    report = HealthReport(sources=[
        _source("candles_1d", 1.0),
        _source("candles_15m", 1.0),
        _source("news_edgar", 40.0),  # kritik
    ])
    assert report.level is HealthLevel.CRITICAL
    assert not report.is_healthy


def test_hepsi_taze_ise_saglikli():
    report = HealthReport(sources=[
        _source("candles_1d", 1.0),
        _source("candles_15m", 0.5),
        _source("news_edgar", 2.0),
    ])
    assert report.is_healthy
    assert report.alert_text() is None


def test_alarm_metni_sorunlari_listeler():
    report = HealthReport(sources=[
        _source("candles_1d", 1.0),
        _source("candles_15m", 8.0),
    ])
    text = report.alert_text()
    assert text is not None
    assert "15dk" in text
    assert "KALICI KAYIP" in text


def test_alarm_metni_baslamamis_kaynagi_kayip_gibi_gostermez():
    report = HealthReport(sources=[_source("shadow_signals", None, never_started=True)])
    text = report.alert_text()
    assert text is not None
    assert "kurulum" in text
    assert "KALICI KAYIP" not in text


def test_bos_rapor_saglikli():
    assert HealthReport().is_healthy


# --- Butce tutarliligi ---------------------------------------------------


def test_tum_butceler_tutarli():
    for key, budget in BUDGETS.items():
        assert budget.warning_days < budget.critical_days, f"{key}: uyari >= kritik"
        assert budget.warning_days > 0
        assert budget.name


def test_telafi_edilemez_kaynaklar_aciklamali():
    """Kalici kayip riski tasiyan kaynaklar NEDENINI yazmali."""
    for budget in BUDGETS.values():
        if not budget.is_recoverable:
            assert budget.description, f"{budget.name}: aciklama yok"


def test_gercek_kontrol_calisir(db_session):
    """Duman testi: bos bir DB'de cokmeden rapor uretir."""
    from src.monitoring.data_health import check_health
    from src.shadow.store import ShadowStore

    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        store = ShadowStore(__import__("pathlib").Path(tmp) / "s.jsonl")
        report = check_health(session=db_session, shadow_store=store)
    assert len(report.sources) == 5
    assert report.render()
