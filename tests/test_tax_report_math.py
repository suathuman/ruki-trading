"""Vergi raporu: elle hesaplanmis ornekler, yil sinirlari, backfill (Bolum 21.3)."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import UTC, datetime

import pytest

from src.db.models import Direction, Trade
from src.reporting import tax
from src.reporting.tax import TaxReport, TaxRow, backfill_fx_rates, build_report


def _row(
    pnl,
    spread=0.0,
    rate_open=0.90,
    rate_close=0.92,
    hold=1.0,
    lev=1.0,
    closed=datetime(2026, 5, 4, 18, tzinfo=UTC),
):
    return TaxRow(
        opened=datetime(2026, 5, 1, 14, tzinfo=UTC),
        closed=closed,
        ticker="AAPL",
        direction="long",
        size=2.0,
        entry_price=100.0,
        exit_price=110.0,
        currency="USD",
        pnl=pnl,
        spread=spread,
        chf_rate_open=rate_open,
        chf_rate_close=rate_close,
        holding_days=hold,
        leverage_used=lev,
        environment="live",
    )


def _trade(ref, close, env="live", **kw):
    base = {
        "deal_reference": ref,
        "timestamp_open": datetime(2026, 1, 2, tzinfo=UTC),
        "timestamp_close": close,
        "ticker": "AAPL",
        "direction": Direction.LONG,
        "entry_price": 100.0,
        "size": 5.0,
        "stop": 95.0,
        "target": 110.0,
        "neden_calismali": "t",
        "neden_yanilmis_olurum": "t",
        "beklenen_deger_usd": 1.0,
        "tahmini_maliyet_usd": 1.0,
        "guven_skoru": 0.6,
        "confluence_score": 0.7,
        "regime": "trend",
        "exit_price": 110.0,
        "pnl_usd": 50.0,
        "equity_at_open": 2000.0,
        "leverage_used": 1.0,
        "drawdown_at_open": 0.0,
        "environment": env,
    }
    base.update(kw)
    return Trade(**base)


# --- elle hesap -----------------------------------------------------------


def test_chf_toplami_elle_hesap():
    # +100*0.92 = 92 ; -40*0.92 = -36.8 ; +10*0.50 = 5  -> 60.2
    rows = [_row(100), _row(-40), _row(10, rate_close=0.50)]
    rep = TaxReport(year=2026, rows=rows)
    assert rep.net_pnl_chf == pytest.approx(60.2)
    assert rep.net_pnl == pytest.approx(70.0)
    assert rep.gross_profit == pytest.approx(110.0)
    assert rep.gross_loss == pytest.approx(40.0)
    assert rows[1].pnl_chf == pytest.approx(-36.8)


def test_spread_chf_ve_toplam_spread():
    rep = TaxReport(year=2026, rows=[_row(1, spread=1.5), _row(1, spread=2.5, rate_close=0.5)])
    assert rep.total_spread == pytest.approx(4.0)
    assert rep.rows[0].spread_chf == pytest.approx(1.5 * 0.92)
    assert rep.rows[1].spread_chf == pytest.approx(1.25)
    assert _row(1, rate_close=None).spread_chf is None


def test_kayip_chf_negatif_kapanis_kuruyla():
    """Acilis kuru PnL'e uygulanmaz; yalnizca kapanis kuru."""
    r = _row(-50, rate_open=0.1, rate_close=0.8)
    assert r.pnl_chf == pytest.approx(-40.0)


def test_bos_rapor_sifirlar():
    rep = TaxReport(year=2026)
    assert rep.n == 0 and rep.net_pnl == 0 and rep.gross_loss == 0
    assert rep.mean_holding_days == 0.0
    assert rep.net_pnl_chf == 0  # bos toplam; eksik kur yok
    assert rep.used_leverage is False
    text = rep.render()
    assert "VERGI RAPORU — 2026" in text and "UYARI" not in text


def test_ortalama_tutma_ve_kaldirac_siniri():
    rep = TaxReport(year=2026, rows=[_row(1, hold=1.0), _row(1, hold=4.0)])
    assert rep.mean_holding_days == pytest.approx(2.5)
    assert rep.used_leverage is False  # tam 1.0 kaldirac degildir
    assert TaxReport(year=2026, rows=[_row(1, lev=1.01)]).used_leverage is True


def test_sifir_pnl_ne_kar_ne_zarar():
    rep = TaxReport(year=2026, rows=[_row(0.0)])
    assert rep.gross_profit == 0 and rep.gross_loss == 0 and rep.net_pnl_chf == 0


def test_render_toplamlar_ve_chf_satiri():
    rep = TaxReport(year=2026, rows=[_row(1234.5), _row(-34.5)])
    text = rep.render()
    assert "1,234.50 USD" in text
    assert "34.50 USD" in text
    assert "1,200.00 USD" in text  # NET
    assert f"{1200 * 0.92:,.2f} CHF" in text
    assert "hesaplanamadi" not in text


def test_render_eksik_kurda_chf_hesaplanamadi():
    text = TaxReport(year=2026, rows=[_row(5), _row(5, rate_close=None)]).render()
    assert "hesaplanamadi" in text
    assert "UYARI: 1 islemde" in text


def test_acilis_kuru_eksik_yalniz_has_fx_false_ama_pnl_chf_var():
    r = _row(10, rate_open=None, rate_close=0.9)
    assert r.pnl_chf == pytest.approx(9.0)
    assert not r.has_fx_record
    assert TaxReport(year=2026, rows=[r]).missing_fx == 1
    # toplam CHF verilir (kapanis kuru var) ama uyari da var
    assert TaxReport(year=2026, rows=[r]).net_pnl_chf == pytest.approx(9.0)


def test_as_dict_yuvarlama_ve_yerel_saat():
    # 18:00 UTC mayis -> CEST 20:00
    d = _row(12.345678, spread=0.123456, rate_open=0.912345678, rate_close=0.9).as_dict()
    assert d["kapanis"] == "2026-05-04 20:00"
    assert d["acilis"] == "2026-05-01 16:00"
    assert d["kar_zarar"] == 12.35
    assert d["spread"] == 0.1235
    assert d["chf_kuru_acilis"] == 0.91235
    assert d["kar_zarar_chf"] == round(12.345678 * 0.9, 2)


def test_as_dict_eksik_kur_bos_string():
    d = _row(5, rate_open=None, rate_close=None).as_dict()
    assert d["chf_kuru_acilis"] == "" and d["chf_kuru_kapanis"] == "" and d["kar_zarar_chf"] == ""


def test_csv_gidis_donus_ve_siralama():
    late = _row(-3.0, closed=datetime(2026, 9, 1, tzinfo=UTC))
    early = _row(7.0)
    rows = list(csv.DictReader(io.StringIO(TaxReport(year=2026, rows=[late, early]).to_csv())))
    assert [r["kar_zarar"] for r in rows] == ["7.0", "-3.0"]
    assert rows[0]["para_birimi"] == "USD" and rows[0]["ortam"] == "live"


# --- build_report: yil sinirlari, ortam, bos alanlar ---------------------------


def test_yil_sinirlari_zurich(db_session):
    """Yil siniri Europe/Zurich yerel gece yarisi (kis: UTC+1). Eski beklenti
    UTC gece yarisiydi (2026: n=2, 2027: n=1)."""
    db_session.add_all(
        [
            _trade("in-first", datetime(2025, 12, 31, 23, 0, 0, tzinfo=UTC)),  # 01.01 00:00 CET
            _trade("in-last", datetime(2026, 12, 31, 22, 59, 59, tzinfo=UTC)),
            _trade("out-next", datetime(2026, 12, 31, 23, 0, 0, tzinfo=UTC)),  # 2027 yerel
            _trade("out-prev", datetime(2025, 12, 31, 22, 59, 59, tzinfo=UTC)),
            _trade("open", None),
        ]
    )
    db_session.commit()
    rep = build_report(db_session, 2026)
    assert rep.n == 2 and rep.year == 2026
    assert build_report(db_session, 2027).n == 1
    assert build_report(db_session, 2025).n == 1
    assert build_report(db_session, 2024).n == 0


def test_varsayilan_ortam_live_ve_paper_ayri(db_session):
    db_session.add_all(
        [
            _trade("l", datetime(2026, 3, 1, tzinfo=UTC), env="live", pnl_usd=10.0),
            _trade("p", datetime(2026, 3, 1, tzinfo=UTC), env="paper", pnl_usd=999.0),
            _trade("d", datetime(2026, 3, 1, tzinfo=UTC), env="demo", pnl_usd=999.0),
        ]
    )
    db_session.commit()
    assert build_report(db_session, 2026).net_pnl == pytest.approx(10.0)
    assert build_report(db_session, 2026, "paper").net_pnl == pytest.approx(999.0)


def test_build_report_bos_alanlar_varsayilanlara(db_session):
    db_session.add(
        _trade(
            "nulls",
            datetime(2026, 3, 1, tzinfo=UTC),
            exit_price=None,
            pnl_usd=None,
            currency=None,
            holding_period_seconds=None,
            realized_spread_usd=None,
        )
    )
    db_session.commit()
    (row,) = build_report(db_session, 2026).rows
    assert (row.exit_price, row.pnl, row.spread, row.currency) == (0.0, 0.0, 0.0, "USD")
    assert row.holding_days == 0.0
    assert row.chf_rate_open is None and row.direction == "long"


def test_build_report_chf_ve_tutma_suresi(db_session):
    db_session.add_all(
        [
            _trade(
                "a",
                datetime(2026, 3, 1, tzinfo=UTC),
                pnl_usd=100.0,
                currency="EUR",
                holding_period_seconds=172800,
                chf_rate_open=0.95,
                chf_rate_close=0.97,
                realized_spread_usd=2.0,
                leverage_used=2.0,
            ),
            _trade(
                "b",
                datetime(2026, 3, 2, tzinfo=UTC),
                pnl_usd=-20.0,
                chf_rate_open=0.9,
                chf_rate_close=0.5,
            ),
        ]
    )
    db_session.commit()
    rep = build_report(db_session, 2026)
    assert rep.net_pnl_chf == pytest.approx(97.0 - 10.0)
    assert rep.missing_fx == 0 and rep.used_leverage
    a = next(r for r in rep.rows if r.currency == "EUR")
    assert a.holding_days == pytest.approx(2.0) and a.spread == 2.0


def test_zurich_yil_siniri_yerel_saate_gore(db_session):
    """31.12 23:30 UTC = Zurich 01.01 00:30 -> 2027 raporunda (eski davranis:
    UTC kesimi nedeniyle 2026 raporunda, CSV'de 2027 tarihli). Kesim Zurich
    yerel saatine gore; kis (UTC+1) ve yaz (UTC+2) siniri dogrulanir."""
    db_session.add_all(
        [
            _trade("edge", datetime(2026, 12, 31, 23, 30, tzinfo=UTC)),
            _trade("last-local", datetime(2026, 12, 31, 22, 59, 59, tzinfo=UTC)),
            _trade("prev-year-local", datetime(2025, 12, 31, 23, 0, 0, tzinfo=UTC)),
        ]
    )
    db_session.commit()
    r26 = build_report(db_session, 2026)
    assert sorted(r.as_dict()["kapanis"][:4] for r in r26.rows) == ["2026", "2026"]
    (edge,) = build_report(db_session, 2027).rows
    assert edge.as_dict()["kapanis"].startswith("2027-01-01 00:30")


# --- backfill_fx_rates -----------------------------------------------------


@dataclass
class _R:
    rate: float


class _FakeFx:
    def __init__(self, table):
        self.table = table
        self.calls = []

    def get(self, when, base, quote):
        self.calls.append((when, base, quote))
        return self.table.get(when)


def test_backfill_kayit_yoksa_sifir(db_session, monkeypatch):
    monkeypatch.setattr("src.data.fx.FxRates", lambda: pytest.fail("kullanilmamali"))
    assert backfill_fx_rates(db_session) == (0, 0)


def test_backfill_dry_run_yazmaz_gercek_yazar(db_session, monkeypatch):
    d_open = datetime(2026, 1, 2, tzinfo=UTC).date()
    d_close = datetime(2026, 3, 1, tzinfo=UTC).date()
    fake = _FakeFx({d_open: _R(0.91), d_close: _R(0.93)})
    monkeypatch.setattr("src.data.fx.FxRates", lambda: fake)
    db_session.add_all(
        [
            _trade("miss", datetime(2026, 3, 1, tzinfo=UTC), currency="EUR"),
            _trade("have", datetime(2026, 3, 1, tzinfo=UTC), chf_rate_open=1.0, chf_rate_close=1.0),
            _trade("open", None),
        ]
    )
    db_session.commit()

    assert backfill_fx_rates(db_session) == (1, 1)  # dry_run varsayilan
    db_session.expire_all()
    t = db_session.query(Trade).filter_by(deal_reference="miss").one()
    assert t.chf_rate_close is None
    assert fake.calls[0][1:] == ("EUR", "CHF")

    assert backfill_fx_rates(db_session, dry_run=False) == (1, 1)
    db_session.commit()
    t = db_session.query(Trade).filter_by(deal_reference="miss").one()
    assert (t.chf_rate_open, t.chf_rate_close) == (0.91, 0.93)
    have = db_session.query(Trade).filter_by(deal_reference="have").one()
    assert have.chf_rate_close == 1.0
    assert backfill_fx_rates(db_session, dry_run=False) == (0, 0)


def test_backfill_kur_bulunamazsa_doldurmaz(db_session, monkeypatch):
    monkeypatch.setattr("src.data.fx.FxRates", lambda: _FakeFx({}))
    db_session.add(_trade("m", datetime(2026, 3, 1, tzinfo=UTC)))
    db_session.commit()
    assert backfill_fx_rates(db_session, dry_run=False) == (1, 0)
    db_session.expire_all()
    assert db_session.query(Trade).one().chf_rate_close is None


def test_backfill_kayitli_acilis_kuru_ezilmez_yalniz_eksik_dolar(db_session, monkeypatch):
    """Eski davranis: kayitli chf_rate_open (0.99) tarihsel kurla (0.8) ezilirdi.
    Yeni: kayitli kur korunur, yalniz eksik kapanis kuru doldurulur."""
    d_open = datetime(2026, 1, 2, tzinfo=UTC).date()
    d_close = datetime(2026, 3, 1, tzinfo=UTC).date()
    monkeypatch.setattr("src.data.fx.FxRates", lambda: _FakeFx({d_open: _R(0.8), d_close: _R(0.7)}))
    db_session.add(_trade("half", datetime(2026, 3, 1, tzinfo=UTC), chf_rate_open=0.99))
    db_session.commit()
    backfill_fx_rates(db_session, dry_run=False)
    db_session.commit()
    t = db_session.query(Trade).one()
    assert t.chf_rate_open == 0.99
    assert t.chf_rate_close == 0.7


def test_modul_sabiti_uyari_metni():
    assert "HUKUKI VEYA VERGI TAVSIYESI DEGILDIR" in tax.TaxReport(year=2026).render()


def test_backfill_kur_tarihi_zurich_gunune_gore(db_session, monkeypatch):
    """23:30 UTC (kis) = Zurich ertesi gun 00:30 -> kur ertesi gunun tarihiyle
    aranir (eski davranis: UTC tarihi). Yaz (UTC+2) icin 22:30 UTC de kayar."""
    fake = _FakeFx({})
    monkeypatch.setattr("src.data.fx.FxRates", lambda: fake)
    db_session.add(
        _trade(
            "late",
            datetime(2026, 3, 1, 23, 30, tzinfo=UTC),
            timestamp_open=datetime(2026, 7, 1, 22, 30, tzinfo=UTC),
        )
    )
    db_session.commit()
    backfill_fx_rates(db_session)
    days = [c[0] for c in fake.calls]
    assert days == [datetime(2026, 7, 2).date(), datetime(2026, 3, 2).date()]
