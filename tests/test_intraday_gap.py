"""Gun ici bosluk analizi testleri."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from src.analysis.intraday_gap import (
    SESSION_OPEN_MIN,
    IntradayGapEvent,
    IntradayGapResult,
    build_intraday_events,
    build_placebo_intraday,
    compare,
)
from src.data.news.edgar_historical import EventCalendar, Filing
from src.utils.timeutils import UTC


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
            minute = SESSION_OPEN_MIN + b * 15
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
