"""Vergi raporu ve doviz kuru testleri (Bolum 21.3).

Bolum 21.3: "Sistem tum islemleri vergi beyanina uygun formatta loglar
(tarih, sembol, adet, fiyat, spread, PARA BIRIMI, CHF KURU) ve yillik
rapor uretir."
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta

import pytest

from src.data.fx import FxRate, FxRates
from src.reporting.tax import TaxReport, TaxRow
from src.utils.timeutils import UTC


def _row(
    pnl: float = 100.0,
    chf_open: float | None = 0.88,
    chf_close: float | None = 0.89,
    leverage: float = 1.0,
    holding: float = 5.0,
) -> TaxRow:
    return TaxRow(
        opened=datetime(2026, 3, 2, 15, tzinfo=UTC),
        closed=datetime(2026, 3, 7, 20, tzinfo=UTC),
        ticker="AAPL", direction="long", size=5.0,
        entry_price=100.0, exit_price=120.0, currency="USD",
        pnl=pnl, spread=1.5,
        chf_rate_open=chf_open, chf_rate_close=chf_close,
        holding_days=holding, leverage_used=leverage, environment="live",
    )


# --- Kur kaydi — KRITIK --------------------------------------------------


def test_chf_karsiligi_KAPANIS_kuruyla_hesaplanir():
    """Kazanc/kayip pozisyon KAPANDIGINDA realize olur ve o andaki
    kurla degerlenir."""
    row = _row(pnl=100.0, chf_open=0.88, chf_close=0.90)
    assert row.pnl_chf == pytest.approx(90.0)


def test_kur_kaydi_yoksa_CHF_hesaplanmaz():
    """UYDURMA KUR YAZILMAZ — yanlis kur yanlis vergi beyanidir."""
    row = _row(chf_close=None)
    assert row.pnl_chf is None
    assert not row.has_fx_record


def test_eksik_kur_varken_TOPLAM_CHF_verilmez():
    """Kismi bir CHF toplami, beyanda yaniltici olur."""
    report = TaxReport(year=2026, rows=[_row(), _row(chf_close=None)])
    assert report.net_pnl_chf is None
    assert report.missing_fx == 1


def test_tum_kurlar_varsa_toplam_hesaplanir():
    report = TaxReport(year=2026, rows=[_row(pnl=100, chf_close=0.9), _row(pnl=-50, chf_close=0.9)])
    assert report.net_pnl_chf == pytest.approx(45.0)
    assert report.missing_fx == 0


def test_rapor_eksik_kuru_UYARIR():
    report = TaxReport(year=2026, rows=[_row(chf_close=None)])
    text = report.render()
    assert "kur" in text.lower()
    assert "KAYITLI DEGIL" in text


# --- Bolum 21.3 zorunlu alanlar ------------------------------------------


def test_CSV_tum_zorunlu_alanlari_icerir():
    """Bolum 21.3: tarih, sembol, adet, fiyat, spread, para birimi, CHF kuru."""
    report = TaxReport(year=2026, rows=[_row()])
    reader = csv.DictReader(io.StringIO(report.to_csv()))
    columns = set(reader.fieldnames or [])

    for required in (
        "acilis", "kapanis", "sembol", "adet", "giris_fiyati", "cikis_fiyati",
        "spread", "para_birimi", "chf_kuru_acilis", "chf_kuru_kapanis",
    ):
        assert required in columns, f"Bolum 21.3 alani eksik: {required}"


def test_CSV_kapanisa_gore_sirali():
    early = _row()
    late = _row()
    late.closed = datetime(2026, 6, 1, tzinfo=UTC)
    report = TaxReport(year=2026, rows=[late, early])
    rows = list(csv.DictReader(io.StringIO(report.to_csv())))
    assert rows[0]["kapanis"] < rows[1]["kapanis"]


def test_bos_rapor_bos_csv():
    assert TaxReport(year=2026).to_csv() == ""


# --- Siniflandirma verileri (Bolum 21.2) ---------------------------------


def test_rapor_siniflandirma_verilerini_sunar_ama_KARAR_VERMEZ():
    """'gewerbsmassiger Wertschriftenhandler' bir HUKUK sorusudur;
    sistem karar veremez, yalnizca veriyi sunar."""
    report = TaxReport(year=2026, rows=[_row(leverage=2.0, holding=0.5) for _ in range(50)])
    text = report.render()

    # Veriyi sunuyor
    assert "islem sayisi" in text
    assert "ortalama tutma suresi" in text
    assert "kaldirac kullanildi mi: EVET" in text
    # Ama karar VERMIYOR
    assert "vergi tavsiyesi degildir" in text.lower()
    assert "HUKUK" in text


def test_kaldirac_kullanimi_tespit_edilir():
    assert TaxReport(year=2026, rows=[_row(leverage=1.0)]).used_leverage is False
    assert TaxReport(year=2026, rows=[_row(leverage=2.0)]).used_leverage is True


def test_brut_kazanc_kayip_ayri():
    report = TaxReport(year=2026, rows=[_row(pnl=100), _row(pnl=-40), _row(pnl=25)])
    assert report.gross_profit == pytest.approx(125.0)
    assert report.gross_loss == pytest.approx(40.0)
    assert report.net_pnl == pytest.approx(85.0)


# --- Ortam ayrimi --------------------------------------------------------


def test_paper_islemleri_vergiye_tabi_degil(db_session):
    """paper/demo islemleri rapora GIRMEMELI — beyani yanlis yapardi."""
    from src.db.models import Direction as DbDirection
    from src.db.models import Trade
    from src.reporting.tax import build_report

    for env in ("paper", "live"):
        db_session.add(Trade(
            deal_reference=f"T-{env}", timestamp_open=datetime(2026, 3, 2, tzinfo=UTC),
            timestamp_close=datetime(2026, 3, 7, tzinfo=UTC), ticker="AAPL",
            direction=DbDirection.LONG, entry_price=100.0, size=5.0, stop=95.0, target=110.0,
            neden_calismali="test", neden_yanilmis_olurum="test",
            beklenen_deger_usd=10.0, tahmini_maliyet_usd=1.0, guven_skoru=0.6,
            confluence_score=0.7, regime="trend", exit_price=110.0, pnl_usd=50.0,
            equity_at_open=2000.0, leverage_used=1.0, drawdown_at_open=0.0,
            environment=env,
        ))
    db_session.commit()

    live_report = build_report(db_session, 2026, "live")
    assert live_report.n == 1
    assert live_report.rows[0].environment == "live"


# --- Doviz kuru ----------------------------------------------------------


def test_kur_hafta_sonu_isaretlenir():
    """ECB hafta sonu kur yayinlamaz; en yakin is gunu kullanilir ama
    bu ISARETLENMELIDIR."""
    exact = FxRate("USD", "CHF", 0.88, date(2026, 3, 6), date(2026, 3, 6), "test")
    approx = FxRate("USD", "CHF", 0.88, date(2026, 3, 6), date(2026, 3, 8), "test")
    assert exact.is_exact
    assert not approx.is_exact
    assert "en yakin" in str(approx)


def test_ayni_para_birimi_kuru_bir():
    fx = FxRates(session=object())
    rate = fx.get(date(2026, 3, 2), "CHF", "CHF")
    assert rate is not None and rate.rate == 1.0


def test_kur_donusturur():
    rate = FxRate("USD", "CHF", 0.9, date(2026, 3, 2), date(2026, 3, 2), "test")
    assert rate.convert(100.0) == pytest.approx(90.0)


def test_kur_alinamazsa_None(monkeypatch):
    """Kur bulunamazsa UYDURMA deger dondurulmez."""

    class FailingSession:
        def get(self, *args, **kwargs):  # noqa: ANN002, ANN003, ANN201
            raise RuntimeError("ag yok")

    fx = FxRates(session=FailingSession())
    assert fx.get(date(2026, 3, 2), "USD", "CHF") is None


# --- Paper motoru kuru ISLEM ANINDA kaydediyor mu -----------------------


def test_paper_pozisyonu_kur_alani_tasir():
    import dataclasses

    from src.backtest.paper_engine import PaperPosition

    fields = {f.name for f in dataclasses.fields(PaperPosition)}
    assert "chf_rate_open" in fields, "islem aninda kur kaydedilmiyor (Bolum 21.3)"
    assert "currency" in fields
