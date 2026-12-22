"""Bosluk calismasi testleri.

En kritik iki sey:
  1. Kapanis sonrasi / seans ici ayrimi dogru yapiliyor
  2. Plasebodan DUSUK bir devam "islenebilir bulgu" olarak raporlanmiyor
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from src.analysis.gap_study import (
    GapEvent,
    GapStudyResult,
    build_gap_events,
    build_placebo_gaps,
    compare,
    filter_events,
)
from src.data.news.edgar_historical import EventCalendar, Filing
from src.utils.timeutils import UTC


def _frame(n: int = 120, seed: int = 4) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    closes = 100 * np.exp(np.cumsum(rng.normal(0.0003, 0.01, n)))
    base = datetime(2026, 1, 1, tzinfo=UTC)
    return pd.DataFrame({
        "ts": [base + timedelta(days=i) for i in range(n)],
        "open": closes * (1 + rng.normal(0, 0.004, n)),
        "high": closes * 1.01,
        "low": closes * 0.99,
        "close": closes,
        "volume": rng.integers(1_000_000, 5_000_000, n).astype(float),
    })


def _filing(day: date, hour: int, items=("8.01",)) -> Filing:
    return Filing(
        ticker="TEST", cik="1", form="8-K", filing_date=day, accession=f"a{day}{hour}",
        items=items,
        acceptance_datetime=datetime(day.year, day.month, day.day, hour, tzinfo=UTC),
    )


# --- Kapanis sonrasi ayrimi ---------------------------------------------


def test_kapanis_sonrasi_dosyalama_dahil_edilir():
    frame = _frame()
    day = pd.Timestamp(frame["ts"].iloc[40]).date()
    calendar = EventCalendar()
    calendar.add(_filing(day, hour=20))  # 20:00 UTC = 16:00 ET, kapanis sonrasi

    events = build_gap_events(calendar, {"TEST": frame})
    assert len(events) == 1
    assert events[0].filing_date == day


def test_seans_ici_dosyalama_HARIC_tutulur():
    """Seans icinde dosyalanan bir 8-K farkli bir olgudur; ayni kovaya
    konmasi olcumu kirletir."""
    frame = _frame()
    day = pd.Timestamp(frame["ts"].iloc[40]).date()
    calendar = EventCalendar()
    calendar.add(_filing(day, hour=15))  # 15:00 UTC = 11:00 ET, seans ici

    assert build_gap_events(calendar, {"TEST": frame}) == []


def test_saat_bilgisi_yoksa_dahil_edilmez():
    """Zaman damgasi olmayan dosyalama VARSAYIMLA siniflandirilmaz.

    Filing.timestamp_utc saat yoksa gece yarisina duser; onu "kapanis
    sonrasi" saymak tum olcumu bozardi.
    """
    frame = _frame()
    day = pd.Timestamp(frame["ts"].iloc[40]).date()
    calendar = EventCalendar()
    calendar.add(Filing("TEST", "1", "8-K", day, "acc", items=("8.01",)))  # saat YOK

    assert build_gap_events(calendar, {"TEST": frame}) == []


# --- Bosluk hesabi -------------------------------------------------------


def test_bosluk_ve_gun_ici_dogru_hesaplanir():
    frame = _frame()
    i = 40
    day = pd.Timestamp(frame["ts"].iloc[i]).date()
    calendar = EventCalendar()
    calendar.add(_filing(day, hour=21))

    event = build_gap_events(calendar, {"TEST": frame})[0]
    expected_gap = frame["open"].iloc[i + 1] / frame["close"].iloc[i] - 1
    expected_intraday = frame["close"].iloc[i + 1] / frame["open"].iloc[i + 1] - 1
    assert event.gap_pct == pytest.approx(expected_gap)
    assert event.intraday_pct == pytest.approx(expected_intraday)


def test_devam_bosluk_yonune_gore_isaretlenir():
    """Asagi boslugun ardindan daha fazla dusus = DEVAM (pozitif)."""
    down = GapEvent("X", date(2026, 1, 1), date(2026, 1, 2),
                    gap_pct=-0.05, intraday_pct=-0.02, day2_pct=0.0, day5_pct=-0.03,
                    volume_ratio=2.0)
    assert down.gap_direction == -1
    assert down.continuation_intraday > 0   # dusus surdu -> devam
    assert down.continuation_day5 > 0

    fade = GapEvent("X", date(2026, 1, 1), date(2026, 1, 2),
                    gap_pct=-0.05, intraday_pct=+0.02, day2_pct=0.0, day5_pct=0.0,
                    volume_ratio=2.0)
    assert fade.continuation_intraday < 0   # bosluk geri alindi


# --- Filtreleme ----------------------------------------------------------


def test_filtreler_calisir():
    events = [
        GapEvent("A", date(2026, 1, 1), date(2026, 1, 2), 0.05, 0.0, 0.0, 0.0, 3.0, is_earnings=True),
        GapEvent("B", date(2026, 1, 1), date(2026, 1, 2), -0.01, 0.0, 0.0, 0.0, 1.0),
    ]
    assert len(filter_events(events, min_abs_gap=0.02)) == 1
    assert len(filter_events(events, min_volume_ratio=2.0)) == 1
    assert len(filter_events(events, gap_direction=-1)) == 1
    assert len(filter_events(events, earnings_only=True)) == 1


# --- Plasebo ve raporlama — EN KRITIK -----------------------------------


def test_plasebo_bosluk_uretir():
    data = {f"S{i}": _frame(seed=i) for i in range(4)}
    placebo = build_placebo_gaps(data, n_per_symbol=20)
    assert len(placebo) > 0
    assert len({e.gap_pct for e in placebo}) > 5


def _result(label: str, mean: float, n: int, seed: int = 1) -> GapStudyResult:
    rng = np.random.default_rng(seed)
    events = [
        GapEvent("X", date(2026, 1, 1), date(2026, 1, 2),
                 gap_pct=0.03, intraday_pct=float(v), day2_pct=0.0, day5_pct=0.0,
                 volume_ratio=2.0)
        for v in rng.normal(mean, 0.02, n)
    ]
    return GapStudyResult(label, events)


def test_plasebodan_YUKSEK_devam_islenebilir_sayilir():
    strong = _result("olay", 0.01, 800)
    weak = _result("plasebo", 0.0, 800, seed=2)
    assert "ISLENEBILIR OLAY ETKISI" in compare(strong, weak, "intraday")


def test_plasebodan_DUSUK_devam_ISLENEBILIR_SAYILMAZ():
    """KRITIK: plasebodan az devam eden bir olay, islenebilir bir bulgu
    DEGILDIR — tam tersine piyasanin haberi daha eksiksiz fiyatladigini
    gosterir. Bunu 'olay etkisi var' diye raporlamak, ters yonde bir
    strateji kurulmasina yol acardi."""
    weak = _result("olay", 0.0, 800)
    strong = _result("plasebo", 0.01, 800, seed=2)
    text = compare(weak, strong, "intraday")
    assert "TERS ETKI" in text
    assert "ISLENEBILIR OLAY ETKISI" not in text


def test_anlamsiz_fark_anlamsiz_raporlanir():
    a = _result("olay", 0.0, 100)
    b = _result("plasebo", 0.0005, 100, seed=9)
    assert "anlamsiz" in compare(a, b, "intraday")


def test_bos_sonuc_cokmeden_raporlanir():
    empty = GapStudyResult("bos", [])
    assert "olay yok" in empty.render()
    assert empty.continuation("intraday")["n"] == 0


# --- Olay gunu = kabulun ET takvim gunu (filing_date degil) ---------------


def _bday_frame(start: date, n: int = 60) -> pd.DataFrame:
    """Yalniz is gunleri; ts = seans tarihinin UTC gece yarisi. close_i=100+i, open_i=close_i-1."""
    days = [d for d in (start + timedelta(days=k) for k in range(n * 2)) if d.weekday() < 5][:n]
    closes = 100.0 + np.arange(len(days))
    return pd.DataFrame({
        "ts": [datetime(d.year, d.month, d.day, tzinfo=UTC) for d in days],
        "open": closes - 1.0, "high": closes + 1, "low": closes - 2,
        "close": closes, "volume": np.full(len(days), 1e6),
    })


def _accepted(acc_utc: datetime, filing_date: date, items=("8.01",)) -> Filing:
    return Filing(
        ticker="TEST", cik="1", form="8-K", filing_date=filing_date,
        accession=f"a{acc_utc.isoformat()}", items=items, acceptance_datetime=acc_utc,
    )


def _event_for(frame: pd.DataFrame, *filings: Filing):
    calendar = EventCalendar()
    for f in filings:
        calendar.add(f)
    return build_gap_events(calendar, {"TEST": frame})


def _row(frame: pd.DataFrame, d: date) -> int:
    return [pd.Timestamp(t).date() for t in frame["ts"]].index(d)


def test_kis_20_et_kabul_ET_gunune_capalanir_filing_date_ertesi_gundur():
    # Cars 2024-01-10 20:00 ET = 2024-01-11T01:00Z; EDGAR filingDate = 2024-01-11.
    frame = _bday_frame(date(2023, 12, 1))
    (e,) = _event_for(frame, _accepted(datetime(2024, 1, 11, 1, tzinfo=UTC), date(2024, 1, 11)))
    i = _row(frame, date(2024, 1, 10))
    assert e.filing_date == date(2024, 1, 10)
    assert e.next_session == date(2024, 1, 11)
    assert e.gap_pct == pytest.approx(frame["open"][i + 1] / frame["close"][i] - 1)
    assert e.day5_pct == pytest.approx(frame["close"][i + 5] / frame["close"][i + 1] - 1)


def test_cuma_aksami_kabul_pazartesiye_degil_cumaya_capalanir():
    # Cuma 2024-01-19 20:00 ET = Cumartesi 2024-01-20T01:00Z; filingDate = Pazartesi 01-22.
    frame = _bday_frame(date(2023, 12, 1))
    (e,) = _event_for(frame, _accepted(datetime(2024, 1, 20, 1, tzinfo=UTC), date(2024, 1, 22)))
    i = _row(frame, date(2024, 1, 19))
    assert e.filing_date == date(2024, 1, 19)
    assert e.next_session == date(2024, 1, 22)  # Pazartesi bosluğu atlanmaz
    assert e.gap_pct == pytest.approx(frame["open"][i + 1] / frame["close"][i] - 1)


def test_yaz_16_30_et_kabul_degismez():
    # 2024-07-10 16:30 EDT = 20:30Z; filing_date ayni gun.
    frame = _bday_frame(date(2024, 6, 3))
    (e,) = _event_for(frame, _accepted(datetime(2024, 7, 10, 20, 30, tzinfo=UTC), date(2024, 7, 10)))
    i = _row(frame, date(2024, 7, 10))
    assert e.filing_date == date(2024, 7, 10)
    assert e.gap_pct == pytest.approx(frame["open"][i + 1] / frame["close"][i] - 1)


def test_ET_gunu_mum_yoksa_olay_atlanir():
    frame = _bday_frame(date(2023, 12, 1))
    # Cumartesi 2024-01-13 16:00 ET (21:00Z); filingDate Pazartesi 01-15 (mum VAR) — yine de atlanir.
    assert _event_for(frame, _accepted(datetime(2024, 1, 13, 21, tzinfo=UTC), date(2024, 1, 15))) == []
    # Tatil: 2024-01-15 (MLK) 16:00 ET, o gun mum yok.
    holiday = frame[pd.to_datetime(frame["ts"]).dt.date != date(2024, 1, 15)].reset_index(drop=True)
    assert _event_for(holiday, _accepted(datetime(2024, 1, 15, 21, tzinfo=UTC), date(2024, 1, 16))) == []


def test_ayni_ET_gunu_farkli_filing_date_tek_olayda_birlesir():
    frame = _bday_frame(date(2023, 12, 1))
    a = _accepted(datetime(2024, 1, 10, 21, 30, tzinfo=UTC), date(2024, 1, 10), items=("2.02",))  # 16:30 ET
    b = _accepted(datetime(2024, 1, 11, 1, tzinfo=UTC), date(2024, 1, 11), items=("9.01",))  # 20:00 ET
    (e,) = _event_for(frame, a, b)
    assert e.filing_date == date(2024, 1, 10)
    assert sorted(e.item_codes) == ["2.02", "9.01"] and e.is_earnings
