"""Anomali olcum betiginin look-ahead ve bayatlik disiplini.

Bu testler betigin ISTATISTIGINI degil, ZAMAN DISIPLININI korur.
Bir anomali olcumunde en kolay yapilan iki hata:

  1. Bilginin sunuldugu GUN islem yapmak (o gun fiyat zaten tepki
     vermistir; gercek hayatta o fiyattan girilemez)
  2. Eski bir bilanco degerini sonsuza kadar tasimak (raporlamayi
     birakmis sirket yillarca ayni dilimde kalir)

Ikisi de backtest'i sessizce guzellestirir.
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_script():
    """Betigi modul olarak yukler (scripts/ paket degil)."""
    spec = importlib.util.spec_from_file_location(
        "measure_anomalies", ROOT / "scripts" / "measure_anomalies.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["measure_anomalies"] = module
    spec.loader.exec_module(module)
    return module


script = _load_script()


def _prices(start: date, n: int, step: float = 1.0) -> dict:
    """Her gun 1 birim artan basit bir seri (hafta sonlari atlanir)."""
    dates, closes = [], []
    day, price = start, 100.0
    while len(dates) < n:
        if day.weekday() < 5:
            dates.append(day)
            closes.append(price)
            price += step
        day += timedelta(days=1)
    return {"TEST": (dates, np.array(closes))}


class TestForwardReturnLookAhead:
    def test_entry_is_next_session_not_same_day(self):
        """Bilgi gunu DEGIL, sonraki seans giris fiyatidir.

        Bilanco sunuldugu gun fiyat zaten tepki vermistir; o gunun
        kapanisindan girmek, gerceklesemeyecek bir fiyati varsaymaktir.
        """
        prices = _prices(date(2024, 1, 1), 40)
        dates, closes = prices["TEST"]
        signal_day = dates[10]

        result = script.forward_return(prices, "TEST", signal_day, horizon_days=5)
        # Giris dates[11], cikis dates[16] olmali.
        expected = closes[16] / closes[11] - 1
        assert result == pytest.approx(expected)

        # Ayni gunden girseydi farkli (ve daha iyi) bir sonuc cikardi.
        wrong = closes[15] / closes[10] - 1
        assert result != pytest.approx(wrong)

    def test_weekend_maps_forward_within_limit(self):
        """Hafta sonu tarihi, sonraki seansa eslenir."""
        prices = _prices(date(2024, 1, 1), 40)
        dates, _ = prices["TEST"]
        # 2024-01-06 cumartesi; ilk seans 2024-01-01 pazartesi.
        saturday = date(2024, 1, 6)
        assert saturday not in dates
        assert script.forward_return(prices, "TEST", saturday, horizon_days=3) is not None

    def test_date_far_before_series_is_skipped(self):
        """Veri penceresinden ONCEKI tarih ATLANIR, ilk gune eslenmez.

        Bu, projede uc kez yazilan hatanin ta kendisi: eski olaylari
        serinin ilk gunune yigmak sahte bir etki uretir.
        """
        prices = _prices(date(2024, 1, 1), 40)
        ancient = date(2015, 6, 1)
        assert script.forward_return(prices, "TEST", ancient, horizon_days=5) is None

    def test_insufficient_forward_data_returns_none(self):
        """Ufuk seri sonunu asiyorsa gozlem uretilmez."""
        prices = _prices(date(2024, 1, 1), 20)
        dates, _ = prices["TEST"]
        assert script.forward_return(prices, "TEST", dates[18], horizon_days=10) is None

    def test_unknown_ticker(self):
        prices = _prices(date(2024, 1, 1), 30)
        assert script.forward_return(prices, "YOK", date(2024, 1, 5), 5) is None


class TestStaleness:
    def test_staleness_limit_is_defined_and_sane(self):
        """Bayatlik siniri, gecikmis yillik raporu kapsamali ama
        yillarca tasimamali."""
        assert 365 < script.MAX_STALENESS_DAYS < 550

    def test_stale_values_are_dropped_from_ranking(self):
        """Raporlamayi birakmis sirket siralamadan DUSER.

        Iki sirket: biri guncel raporluyor, digeri 3 yil once
        birakmis. Bayat olan dilimlere girmemeli.
        """
        prices = _prices(date(2020, 1, 1), 900)
        dates, _ = prices["TEST"]
        prices["FRESH"] = prices["TEST"]
        prices["STALE"] = prices["TEST"]
        del prices["TEST"]

        recent = dates[600]
        observations = [
            # STALE: cok eski mali donem, uzun sure once sunulmus
            {"ticker": "STALE", "name": "asset_growth", "value": 2.0,
             "as_of": (recent - timedelta(days=1200)).isoformat(),
             "known_at": (recent - timedelta(days=1100)).isoformat()},
            # FRESH: guncel
            {"ticker": "FRESH", "name": "asset_growth", "value": -0.5,
             "as_of": (recent - timedelta(days=60)).isoformat(),
             "known_at": recent.isoformat()},
        ]
        result = script.measure(
            observations, prices, "asset_growth",
            horizon_days=5, quantile=0.5, min_names=2,
        )
        # STALE elendigi icin 2 isimden 1'i kalir -> min_names saglanmaz.
        assert result["n_periods"] == 0


class TestMeasureContract:
    def test_missing_anomaly_returns_empty(self):
        result = script.measure([], {}, "accruals")
        assert result["n_periods"] == 0

    def test_placebo_pool_matches_ranking_pool(self):
        """Plasebo, anomalinin secebilecegi AYNI havuzdan secmeli.

        Farkli havuzdan secmek karsilastirmayi gecersiz kilar: plasebo
        o zaman 'rastgele secim' degil 'farkli bir evren' olur.
        """
        source = (ROOT / "scripts" / "measure_anomalies.py").read_text()
        marker = source.index("# PLASEBO")
        segment = source[marker : marker + 400]
        assert "pool = list(fresh)" in segment, (
            "Plasebo havuzu `fresh` olmali; `current` kullanmak bayat "
            "sirketleri plaseboya sokar ve karsilastirmayi bozar."
        )


class TestNeweyWest:
    """Ortusen gozlem duzeltmesi.

    Bu duzeltme olmadan sahte bir kesif rapor edilecekti: tahakkuk
    anomalisi 252 gunluk ufukta naif t=3.68 verdi (Bonferroni'yi
    gecmis GORUNDU), duzeltilince t=1.47'ye dustu.
    """

    def test_independent_series_matches_naive_t(self):
        """Ortusme yoksa (lag=0) Newey-West naif t ile ayni olmali."""
        rng = np.random.default_rng(5)
        values = rng.normal(0.01, 0.05, 200)
        nw = script.newey_west_t(values, lags=0)
        naive = values.mean() / (values.std(ddof=0) / np.sqrt(len(values)))
        assert nw == pytest.approx(naive, rel=1e-9)

    def test_overlapping_series_gets_lower_t(self):
        """Ortusen seride Newey-West t, naif t'den KUCUK olmali.

        Ortusme pozitif otokorelasyon yaratir; naif t bunu yok sayip
        standart hatayi kucultur ve anlamliligi sisirir.
        """
        rng = np.random.default_rng(9)
        base = rng.normal(0.01, 0.05, 400)
        # 12 kat ortusen getiri: her gozlem 12 komsusunun ortalamasi.
        overlapping = np.convolve(base, np.ones(12) / 12, mode="valid")

        naive = overlapping.mean() / (
            overlapping.std(ddof=1) / np.sqrt(len(overlapping))
        )
        nw = script.newey_west_t(overlapping, lags=11)
        assert abs(nw) < abs(naive), (
            f"Newey-West t ({nw:.2f}) naif t'den ({naive:.2f}) kucuk olmali; "
            "buyukse duzeltme ters calisiyor."
        )
        # Ortusme 12 kat ise duzeltme kabaca sqrt(12) mertebesinde olmali.
        assert abs(naive) / abs(nw) > 2.0

    def test_short_series_returns_zero(self):
        assert script.newey_west_t(np.array([1.0]), lags=0) == 0.0
        assert script.newey_west_t(np.array([]), lags=3) == 0.0

    def test_zero_variance_returns_zero(self):
        assert script.newey_west_t(np.ones(50), lags=2) == 0.0

    def test_overlap_is_computed_from_horizon_and_rebalance(self):
        """`overlap` alani, ufuk/dengeleme oranini yansitmali."""
        source = (ROOT / "scripts" / "measure_anomalies.py").read_text()
        assert "round(horizon_days / rebalance_every_days)" in source, (
            "Ortusme derecesi ufuk/dengeleme araligindan turetilmeli; "
            "sabit bir deger kullanmak yanlis lag verir."
        )
