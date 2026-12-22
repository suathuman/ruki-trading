"""scripts/fetch_earnings_calendar.py yazma mantigi (L058). Ag yok, sahte fetch."""

from __future__ import annotations

import importlib.util
import json
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 3, 3)
EARNINGS_CAL_MIN_ENTRIES = 50  # betikteki sabitle ayni; test_min_entries_constant dogrular


@pytest.fixture(scope="module")
def fetcher():  # noqa: ANN201
    spec = importlib.util.spec_from_file_location(
        "fetch_earnings_calendar_under_test", ROOT / "scripts" / "fetch_earnings_calendar.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # yalnizca import; main() calismaz
    return mod


def _good(n=EARNINGS_CAL_MIN_ENTRIES + 10):  # noqa: ANN001, ANN202
    return {f"T{i}": (TODAY + timedelta(days=5)).isoformat() for i in range(n)}


def test_collect_total_failure_returns_empty(fetcher):  # noqa: ANN001
    def boom(t):  # noqa: ANN001, ANN202
        raise RuntimeError("yfinance down")

    assert fetcher.collect([f"T{i}" for i in range(200)], boom, TODAY, 120) == {}


def test_collect_filters_past_and_far_dates(fetcher):  # noqa: ANN001
    dates = {
        "OK": TODAY + timedelta(days=3), "PAST": TODAY - timedelta(days=1),
        "FAR": TODAY + timedelta(days=500), "NONE": None,
    }
    out = fetcher.collect(list(dates), dates.get, TODAY, 120)
    assert out == {"OK": (TODAY + timedelta(days=3)).isoformat()}


def test_empty_result_never_overwrites_existing_calendar(fetcher, tmp_path):  # noqa: ANN001
    f = tmp_path / "cal.json"
    f.write_text(json.dumps(_good()))
    before = f.read_bytes()
    assert fetcher.write_calendar({}, f) is False
    assert fetcher.write_calendar({"AAPL": "2026-03-10"}, f) is False  # cok kucuk
    assert f.read_bytes() == before
    assert list(tmp_path.iterdir()) == [f]  # tmp artigi yok


def test_empty_result_creates_no_file(fetcher, tmp_path):  # noqa: ANN001
    f = tmp_path / "cal.json"
    assert fetcher.write_calendar({}, f) is False
    assert not f.exists()


def test_good_result_is_written_atomically(fetcher, tmp_path, monkeypatch):  # noqa: ANN001
    f = tmp_path / "cal.json"
    f.write_text("{}")
    replaced = []
    real = fetcher.os.replace
    monkeypatch.setattr(
        fetcher.os, "replace", lambda a, b: (replaced.append((Path(a), Path(b))), real(a, b))
    )
    data = _good()
    assert fetcher.write_calendar(data, f) is True
    assert json.loads(f.read_text()) == data
    assert len(replaced) == 1 and replaced[0][1] == f and replaced[0][0].parent == f.parent
    assert list(tmp_path.iterdir()) == [f]


def test_failed_replace_keeps_old_file_and_cleans_tmp(fetcher, tmp_path, monkeypatch):  # noqa: ANN001
    f = tmp_path / "cal.json"
    f.write_text(json.dumps(_good()))
    before = f.read_bytes()

    def fail(a, b):  # noqa: ANN001, ANN202
        raise OSError("disk")

    monkeypatch.setattr(fetcher.os, "replace", fail)
    with pytest.raises(OSError):
        fetcher.write_calendar(_good(70), f)
    assert f.read_bytes() == before
    assert list(tmp_path.iterdir()) == [f]


def test_min_entries_constant(fetcher):  # noqa: ANN001, ANN201
    assert fetcher.EARNINGS_CAL_MIN_ENTRIES == EARNINGS_CAL_MIN_ENTRIES
    try:
        from src.risk import blackout
    except ImportError:  # pragma: no cover
        return
    # Okuyucu tarafi esigi varsa (fix/earnings-calendar-failclosed) ayni olmali.
    if hasattr(blackout, "EARNINGS_CAL_MIN_ENTRIES"):
        assert blackout.EARNINGS_CAL_MIN_ENTRIES == fetcher.EARNINGS_CAL_MIN_ENTRIES
