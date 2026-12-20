"""Ortak sinyal olcum motorunun disiplin testleri.

Bu motor uc farkli sinyal ailesini olcuyor; buradaki bir hata uc
olcumu birden bozar. Test edilen dort sey:

  look-ahead, plasebo havuzu, ortusme duzeltmesi, TEKRARLANABILIRLIK.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest

from src.analysis.signal_lab import (
    correlation_matrix,
    forward_return,
    measure_signal,
    newey_west_t,
)

ROOT = Path(__file__).resolve().parents[1]


def _sessions(start: date, n: int) -> list[date]:
    days, day = [], start
    while len(days) < n:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def _prices(tickers: list[str], n: int = 400, seed: int = 3) -> dict:
    rng = np.random.default_rng(seed)
    dates = _sessions(date(2021, 1, 4), n)
    return {
        t: (dates, 100 * np.cumprod(1 + rng.normal(0.0004, 0.015, n)))
        for t in tickers
    }


class TestForwardReturn:
    def test_enters_next_session(self):
        dates = _sessions(date(2021, 1, 4), 50)
        closes = np.arange(100, 150, dtype=float)
        prices = {"A": (dates, closes)}
        result = forward_return(prices, "A", dates[10], horizon_days=5)
        assert result == pytest.approx(closes[16] / closes[11] - 1)

    def test_date_before_series_is_skipped(self):
        """Pencere disindaki tarih ilk gune ESLENMEZ."""
        prices = _prices(["A"], 100)
        assert forward_return(prices, "A", date(2015, 1, 5), 5) is None

    def test_cache_gives_same_answer(self):
        prices = _prices(["A"], 200)
        dates = prices["A"][0]
        cache: dict = {}
        a = forward_return(prices, "A", dates[50], 10)
        b = forward_return(prices, "A", dates[50], 10, cache)
        assert a == pytest.approx(b)


class TestNeweyWest:
    def test_matches_naive_at_zero_lag(self):
        rng = np.random.default_rng(11)
        values = rng.normal(0.01, 0.05, 150)
        naive = values.mean() / (values.std(ddof=0) / np.sqrt(len(values)))
        assert newey_west_t(values, 0) == pytest.approx(naive, rel=1e-9)

    def test_shrinks_t_for_overlapping_data(self):
        rng = np.random.default_rng(4)
        base = rng.normal(0.01, 0.05, 400)
        overlapping = np.convolve(base, np.ones(12) / 12, mode="valid")
        naive = overlapping.mean() / (overlapping.std(ddof=1) / np.sqrt(len(overlapping)))
        assert abs(newey_west_t(overlapping, 11)) < abs(naive)


class TestReproducibility:
    def test_measurement_is_deterministic_across_runs(self):
        """AYNI girdi AYNI sonucu vermeli.

        Bu test gercek bir hatayi yakalar: plasebo havuzu bir set'ten
        turetildiginde Python'un hash rastgeleligi yuzunden secim her
        calistirmada degisiyordu. Ayni komut t(plasebo)=0.97 ve 1.82
        uretti. Tekrarlanamayan olcum dogrulanamaz.
        """
        tickers = [f"T{i:03d}" for i in range(60)]
        prices = _prices(tickers, 400)
        dates = prices[tickers[0]][0][::21][:12]

        # Skorlar bir SET'ten uretiliyor — hash rastgeleligine acik yer.
        universe = set(tickers)

        def provider(when: date) -> dict[str, float]:
            return {t: float(hash(t) % 100) / 100 for t in universe}

        first = measure_signal("x", dates, provider, prices, horizon_days=21)
        second = measure_signal("x", dates, provider, prices, horizon_days=21)
        assert first.mean_long_short == pytest.approx(second.mean_long_short)
        assert first.t_vs_placebo == pytest.approx(second.t_vs_placebo)
        assert first.placebo_mean == pytest.approx(second.placebo_mean)

    def test_placebo_pool_is_sorted(self):
        """Havuz siralanmis olmali — tekrarlanabilirligin kaynagi."""
        source = (ROOT / "src" / "analysis" / "signal_lab.py").read_text()
        marker = source.index("# PLASEBO")
        segment = source[marker : marker + 900]
        assert "pool = sorted(scores)" in segment, (
            "Plasebo havuzu SIRALI olmali; `list(scores)` calismalar "
            "arasinda farkli sira verir ve olcumu tekrarlanamaz yapar."
        )


class TestSignalMeasurement:
    def test_no_signal_returns_empty(self):
        assert measure_signal("bos", [], lambda d: {}, {}).n_periods == 0

    def test_too_few_names_skipped(self):
        prices = _prices(["A", "B"], 300)
        dates = prices["A"][0][::21][:8]
        result = measure_signal(
            "az", dates, lambda d: {"A": 1.0, "B": 0.0}, prices, min_names=20
        )
        assert result.n_periods == 0

    def test_overlap_reported(self):
        tickers = [f"T{i:02d}" for i in range(40)]
        prices = _prices(tickers, 500)
        dates = prices[tickers[0]][0][::21][:15]
        result = measure_signal(
            "x", dates, lambda d: {t: float(i) for i, t in enumerate(tickers)},
            prices, horizon_days=63, rebalance_every_days=21,
        )
        assert result.overlap == 3

    def test_bonferroni_threshold_rises_with_test_count(self):
        from src.analysis.signal_lab import SignalResult

        r = SignalResult(name="x", n_periods=30, t_vs_placebo=2.5)
        assert r.is_significant(n_tests=1)
        assert not r.is_significant(n_tests=16)

    def test_negative_t_is_never_significant(self):
        """Ters yonde guclu bir sonuc 'kesif' degildir.

        Beklentinin tersi yonde t=-5 cikmasi, sinyalin isaretinin
        yanlis oldugunu dusundurup onu ters cevirme cazibesi yaratir.
        O, veriye bakip hipotez secmektir.
        """
        from src.analysis.signal_lab import SignalResult

        r = SignalResult(name="x", n_periods=30, t_vs_placebo=-5.0)
        assert not r.is_significant(n_tests=1)


class TestCorrelationMatrix:
    def test_diagonal_is_one(self):
        from src.analysis.signal_lab import SignalResult

        rng = np.random.default_rng(2)
        results = [
            SignalResult(name=f"s{i}", n_periods=30, series=rng.normal(0, 1, 30).tolist())
            for i in range(3)
        ]
        matrix, names = correlation_matrix(results)
        assert len(names) == 3
        assert np.allclose(np.diag(matrix), 1.0)

    def test_short_series_excluded(self):
        from src.analysis.signal_lab import SignalResult

        results = [SignalResult(name="kisa", n_periods=2, series=[0.1, 0.2])]
        _, names = correlation_matrix(results)
        assert names == []
