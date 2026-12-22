"""Gun ici bosluk analizi testleri."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from src.analysis.intraday_gap import (
    IntradayGapEvent,
    IntradayGapResult,
    build_intraday_events,
    build_placebo_intraday,
    compare,
)
from src.data.news.edgar_historical import EventCalendar, Filing
from src.utils.timeutils import UTC

_SUMMER_OPEN_UTC_MIN = 13 * 60 + 30  # EDT: 09:30 ET = 13:30 UTC


def _intraday(days: int = 10, bars_per_day: int = 26, seed: int = 2) -> pd.DataFrame:
    """15dk mumlar, 13:30-20:00 UTC seansi."""
    rng = np.random.default_rng(seed)
    rows = []
    price = 100.0
    for d in range(days):
        day = date(2026, 7, 6) + timedelta(days=d)
        if day.weekday() >= 5:
            continue
        price *= 1 + rng.normal(0, 0.01)  # gece boslugu
        for b in range(bars_per_day):
            minute = _SUMMER_OPEN_UTC_MIN + b * 15
            price *= 1 + rng.normal(0.0002, 0.002)
            rows.append({
                "ts": datetime(day.year, day.month, day.day, minute // 60, minute % 60, tzinfo=UTC),
                "open": price * 0.999, "high": price * 1.002,
                "low": price * 0.998, "close": price,
                "volume": 100_000.0,
            })
    return pd.DataFrame(rows)


def _daily(intraday: pd.DataFrame) -> pd.DataFrame:
    ts = pd.to_datetime(intraday["ts"], utc=True)
    grouped = intraday.assign(_d=ts.dt.date).groupby("_d")
    return pd.DataFrame({
        "ts": [datetime(d.year, d.month, d.day, tzinfo=UTC) for d in grouped.groups],
        "open": grouped["open"].first().values,
        "high": grouped["high"].max().values,
        "low": grouped["low"].min().values,
        "close": grouped["close"].last().values,
        "volume": grouped["volume"].sum().values,
    })


def _filing(day: date, hour: int = 21) -> Filing:
    return Filing(
        ticker="TEST", cik="1", form="8-K", filing_date=day, accession=f"a{day}",
        items=("2.02",),
        acceptance_datetime=datetime(day.year, day.month, day.day, hour, tzinfo=UTC),
    )


# --- Olay kurulumu -------------------------------------------------------


def test_kapanis_sonrasi_dosyalama_sonraki_seansa_eslenir():
    bars = _intraday()
    daily = _daily(bars)
    days = sorted(pd.to_datetime(bars["ts"], utc=True).dt.date.unique())

    calendar = EventCalendar()
    calendar.add(_filing(days[2], hour=21))

    events = build_intraday_events(calendar, {"TEST": bars}, {"TEST": daily})
    assert len(events) == 1
    assert events[0].session_date == days[3], "dosyalama gunune degil SONRAKI seansa eslenmeli"


def test_seans_ici_dosyalama_haric():
    bars = _intraday()
    days = sorted(pd.to_datetime(bars["ts"], utc=True).dt.date.unique())
    calendar = EventCalendar()
    calendar.add(_filing(days[2], hour=15))  # seans ici
    assert build_intraday_events(calendar, {"TEST": bars}, {"TEST": _daily(bars)}) == []


def test_PENCERE_DISI_DOSYALAMA_ESLENMEZ():
    """KRITIK: intraday penceresinden onceki dosyalama, pencerenin ilk
    gunune eslenmemeli. Olculen hata: 210 olay yerine 8.654."""
    bars = _intraday()
    calendar = EventCalendar()
    calendar.add(_filing(date(2021, 5, 3), hour=21))  # cok eski
    assert build_intraday_events(calendar, {"TEST": bars}, {"TEST": _daily(bars)}) == []


def test_bosluk_esigi_uygulanir():
    bars = _intraday()
    daily = _daily(bars)
    days = sorted(pd.to_datetime(bars["ts"], utc=True).dt.date.unique())
    calendar = EventCalendar()
    for day in days[:-1]:
        calendar.add(_filing(day, hour=21))

    hepsi = build_intraday_events(calendar, {"TEST": bars}, {"TEST": daily})
    filtreli = build_intraday_events(
        calendar, {"TEST": bars}, {"TEST": daily}, min_abs_gap=0.05
    )
    assert len(filtreli) <= len(hepsi)


# --- Egri hesabi ---------------------------------------------------------


def test_kumulatif_ve_marjinal_egri():
    returns = np.array([0.001, 0.002, -0.001, 0.003])
    minutes = np.array([15, 30, 45, 60])
    event = IntradayGapEvent("X", date(2026, 7, 6), 0.02, returns, minutes)

    assert event.cumulative_at(15) == pytest.approx(0.001)
    assert event.cumulative_at(30) == pytest.approx(0.003)
    assert event.cumulative_at(60) == pytest.approx(0.005)


def test_devam_bosluk_yonune_gore_isaretlenir():
    returns = np.array([-0.002, -0.001])
    minutes = np.array([15, 30])
    asagi = IntradayGapEvent("X", date(2026, 7, 6), -0.03, returns, minutes)
    # Asagi boslugun ardindan daha fazla dusus = DEVAM
    assert asagi.continuation_at(30) > 0

    yukari = IntradayGapEvent("X", date(2026, 7, 6), +0.03, returns, minutes)
    assert yukari.continuation_at(30) < 0  # yukari bosluk geri alindi


def test_marjinal_egri_katkinin_yerini_gosterir():
    """Kumulatif egri 'ne kadar', marjinal 'nerede' der."""
    events = []
    for _ in range(50):
        # Tum hareket ilk 15 dakikada
        returns = np.array([0.01, 0.0, 0.0, 0.0])
        events.append(
            IntradayGapEvent("X", date(2026, 7, 6), 0.02, returns, np.array([15, 30, 45, 60]))
        )
    result = IntradayGapResult("test", events, checkpoints=(15, 30, 60))
    marginal = result.marginal_curve()
    assert marginal[15]["mean"] > 0
    assert marginal[30]["mean"] == pytest.approx(0.0)
    assert marginal[60]["mean"] == pytest.approx(0.0)


def test_bos_sonuc_cokmez():
    result = IntradayGapResult("bos", [])
    assert "olay yok" in result.render()
    assert result.continuation_curve()[15]["n"] == 0


# --- Plasebo -------------------------------------------------------------


def test_plasebo_uretilir():
    bars = _intraday(days=20)
    placebo = build_placebo_intraday({"TEST": bars}, {"TEST": _daily(bars)}, n_per_symbol=5)
    assert len(placebo) > 0


def test_karsilastirma_ters_etkiyi_ayirir():
    def result(mean: float, n: int, seed: int) -> IntradayGapResult:
        rng = np.random.default_rng(seed)
        events = [
            IntradayGapEvent(
                "X", date(2026, 7, 6), 0.02,
                np.array([rng.normal(mean, 0.005)]), np.array([15]),
            )
            for _ in range(n)
        ]
        return IntradayGapResult("t", events, checkpoints=(15,))

    strong = result(0.004, 400, 1)
    weak = result(0.0, 400, 2)
    assert "ISLENEBILIR OLAY ETKISI" in compare(strong, weak, 15)
    assert "TERS ETKI" in compare(weak, strong, 15)


# --- DST / ET seans (kis EST = 14:30-21:00 UTC) ----------------------------

_ET = ZoneInfo("America/New_York")


def _et_bars(days: list[date], bars_per_day: int = 26, start_et: tuple[int, int] = (9, 30),
             seed: int = 5) -> pd.DataFrame:
    """15dk mumlar; ET yerel saatinden UTC'ye cevrilir (DST-dogru)."""
    rng = np.random.default_rng(seed)
    rows = []
    price = 100.0
    for day in days:
        price *= 1 + rng.normal(0, 0.01)
        first = datetime(day.year, day.month, day.day, *start_et, tzinfo=_ET)
        for b in range(bars_per_day):
            price *= 1 + rng.normal(0.0002, 0.002)
            rows.append({
                "ts": (first + timedelta(minutes=15 * b)).astimezone(UTC),
                "open": price * 0.999, "high": price * 1.002,
                "low": price * 0.998, "close": price, "volume": 1e5,
            })
    return pd.DataFrame(rows)


def test_kis_seansinin_ilk_mumu_14_30_utc_acilistir():
    bars = _et_bars([date(2026, 1, 14), date(2026, 1, 15), date(2026, 1, 16)])
    # Ek: 13:45 UTC = 08:45 ET piyasa oncesi mum, seansa GIRMEMELI.
    pre = pd.DataFrame([{
        "ts": datetime(2026, 1, 15, 13, 45, tzinfo=UTC),
        "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0, "volume": 1.0,
    }])
    bars = pd.concat([bars, pre], ignore_index=True)
    daily = _daily(bars)
    calendar = EventCalendar()
    calendar.add(_filing(date(2026, 1, 14), hour=21))  # 16:00 ET

    events = build_intraday_events(calendar, {"TEST": bars}, {"TEST": daily})
    assert len(events) == 1
    ev = events[0]
    assert ev.session_date == date(2026, 1, 15)
    # 26 mum, tamami seans icinde; ilk mum 15. dakikada bitiyor, son 390.
    assert len(ev.bar_minutes) == 26
    assert ev.bar_minutes[0] == 15
    assert ev.bar_minutes[-1] == 390
    # Gap, 08:45 ET mumundan (open=1.0) degil 09:30 ET acilisindan hesaplanmali.
    assert abs(ev.gap_pct) < 0.2


def test_kis_seans_disi_mumlar_filtrelenir():
    day = date(2026, 1, 15)
    bars = _et_bars([day], bars_per_day=30, start_et=(9, 15))  # 09:15..16:30 ET
    ts_et = pd.to_datetime(bars["ts"], utc=True).dt.tz_convert(_ET)
    inside = ((ts_et.dt.hour * 60 + ts_et.dt.minute) >= 570) & (
        (ts_et.dt.hour * 60 + ts_et.dt.minute) < 960
    )
    placebo = build_placebo_intraday(
        {"TEST": bars}, {"TEST": _daily(_et_bars([date(2026, 1, 14), day]))},
        n_per_symbol=5,
    )
    assert len(placebo) == 1
    assert len(placebo[0].bar_minutes) == int(inside.sum()) == 26


def test_kis_kapanis_sonrasi_esigi_et_saatine_gore():
    """20:30 UTC = 15:30 ET kis -> kapanis sonrasi (esik 15:00 ET).
    19:30 UTC = 14:30 ET kis -> seans ici, DAHIL EDILMEMELI (eski kod dahil ederdi)."""
    days = [date(2026, 1, 13), date(2026, 1, 14), date(2026, 1, 15)]
    bars = _et_bars(days)
    daily = _daily(bars)

    cal_in = EventCalendar()
    cal_in.add(Filing(
        ticker="TEST", cik="1", form="8-K", filing_date=days[1], accession="x",
        items=("2.02",), acceptance_datetime=datetime(2026, 1, 14, 19, 30, tzinfo=UTC),
    ))
    assert build_intraday_events(cal_in, {"TEST": bars}, {"TEST": daily}) == []

    cal_out = EventCalendar()
    cal_out.add(Filing(
        ticker="TEST", cik="1", form="8-K", filing_date=days[1], accession="y",
        items=("2.02",), acceptance_datetime=datetime(2026, 1, 14, 20, 30, tzinfo=UTC),
    ))
    events = build_intraday_events(cal_out, {"TEST": bars}, {"TEST": daily})
    assert [e.session_date for e in events] == [days[2]]


def test_dst_gecis_haftasi_her_gun_tam_seans():
    # ABD DST 2026-03-08'de basliyor (Pzt 9 Mart ilk EDT seansi).
    days = [date(2026, 3, 4), date(2026, 3, 5), date(2026, 3, 6),
            date(2026, 3, 9), date(2026, 3, 10)]
    bars = _et_bars(days)
    daily = _daily(bars)
    # Gecis oncesi/sonrasi UTC acilis saati farkli olmali (test gecerliligi).
    first_utc = {d: g["ts"].min().hour for d, g in bars.groupby(pd.to_datetime(bars["ts"]).dt.date)}
    assert first_utc[date(2026, 3, 6)] == 14 and first_utc[date(2026, 3, 9)] == 13

    calendar = EventCalendar()
    for d in days[:-1]:
        # 16:30 ET dosyalama (UTC saati DST'ye gore degisir).
        et = datetime(d.year, d.month, d.day, 16, 30, tzinfo=_ET).astimezone(UTC)
        calendar.add(Filing(
            ticker="TEST", cik="1", form="8-K", filing_date=d, accession=f"a{d}",
            items=("2.02",), acceptance_datetime=et,
        ))
    events = build_intraday_events(calendar, {"TEST": bars}, {"TEST": daily})
    assert sorted(e.session_date for e in events) == days[1:]
    assert all(len(e.bar_minutes) == 26 and e.bar_minutes[0] == 15 for e in events)


def test_yaz_sonucu_degismez_ve_eski_utc_parametresi_calisir():
    bars = _intraday()  # 13:30 UTC temelli temmuz seansi
    daily = _daily(bars)
    days = sorted(pd.to_datetime(bars["ts"], utc=True).dt.date.unique())
    calendar = EventCalendar()
    calendar.add(_filing(days[2], hour=21))
    new = build_intraday_events(calendar, {"TEST": bars}, {"TEST": daily})
    legacy = build_intraday_events(
        calendar, {"TEST": bars}, {"TEST": daily}, after_hours_from_utc_hour=19
    )
    assert len(new) == len(legacy) == 1
    assert new[0].session_date == days[3]
    assert new[0].bar_minutes.tolist() == list(range(15, 391, 15))
    np.testing.assert_allclose(new[0].bar_returns, legacy[0].bar_returns)


# --- Olay gunu = kabulun ET takvim gunu (filing_date degil) ---------------


def _anchor_setup(days: list[date]):
    bars = _et_bars(days)
    return bars, _daily(bars)


def _accepted(acc_utc: datetime, filing_date: date) -> Filing:
    return Filing(
        ticker="TEST", cik="1", form="8-K", filing_date=filing_date,
        accession=f"a{acc_utc.isoformat()}", items=("2.02",), acceptance_datetime=acc_utc,
    )


def _run(bars, daily, filing: Filing):
    calendar = EventCalendar()
    calendar.add(filing)
    return build_intraday_events(calendar, {"TEST": bars}, {"TEST": daily})


def _expected_gap(bars, daily, prior: date, session: date) -> float:
    dd = [pd.Timestamp(t).date() for t in daily["ts"]]
    prior_close = float(daily["close"].iloc[dd.index(prior)])
    ts = pd.to_datetime(bars["ts"], utc=True).dt.tz_convert(_ET)
    first = bars[(ts.dt.date == session)].iloc[0]
    return float(first["open"]) / prior_close - 1


def test_kis_20_et_kabul_onceki_gunun_kapanisindan_hesaplanir():
    days = [date(2024, 1, d) for d in (8, 9, 10, 11, 12)]
    bars, daily = _anchor_setup(days)
    # Jan-10 20:00 ET = Jan-11T01:00Z; filingDate = Jan-11.
    (e,) = _run(bars, daily, _accepted(datetime(2024, 1, 11, 1, tzinfo=UTC), date(2024, 1, 11)))
    assert e.session_date == date(2024, 1, 11)
    assert e.gap_pct == pytest.approx(_expected_gap(bars, daily, date(2024, 1, 10), date(2024, 1, 11)))


def test_cuma_aksami_kabul_pazartesi_bosluguna_eslenir():
    days = [date(2024, 1, d) for d in (17, 18, 19, 22, 23)]
    bars, daily = _anchor_setup(days)
    # Cuma Jan-19 20:00 ET = Cmt Jan-20T01:00Z; filingDate = Pzt Jan-22.
    (e,) = _run(bars, daily, _accepted(datetime(2024, 1, 20, 1, tzinfo=UTC), date(2024, 1, 22)))
    assert e.session_date == date(2024, 1, 22)
    assert e.gap_pct == pytest.approx(_expected_gap(bars, daily, date(2024, 1, 19), date(2024, 1, 22)))


def test_yaz_16_30_et_kabul_degismez():
    days = [date(2024, 7, d) for d in (9, 10, 11, 12)]
    bars, daily = _anchor_setup(days)
    (e,) = _run(bars, daily, _accepted(datetime(2024, 7, 10, 20, 30, tzinfo=UTC), date(2024, 7, 10)))
    assert e.session_date == date(2024, 7, 11)
    assert e.gap_pct == pytest.approx(_expected_gap(bars, daily, date(2024, 7, 10), date(2024, 7, 11)))


def test_ET_gunu_mum_yoksa_olay_atlanir():
    days = [date(2024, 1, d) for d in (17, 18, 19, 22, 23)]
    bars, daily = _anchor_setup(days)
    # Cumartesi 16:00 ET; filingDate Pzt (mum var) — yine de atlanir.
    assert _run(bars, daily, _accepted(datetime(2024, 1, 20, 21, tzinfo=UTC), date(2024, 1, 22))) == []
