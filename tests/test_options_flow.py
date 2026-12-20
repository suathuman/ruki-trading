"""Opsiyon zinciri ozet testleri.

Bu modul BUGUN BACKTEST EDILEMEYEN bir sinyal icindir: sembol bazinda
tarihsel opsiyon verisi ucretsiz mevcut degil. Testler, ileriye donuk
biriken verinin DOGRU ozetlendigini korur — cunku hata alti ay sonra,
veri birikince fark edilir ve o zaman geri donulemez.
"""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import pytest

from src.data.options_flow import (
    MIN_OPEN_INTEREST,
    OptionsBook,
    OptionsSnapshot,
    summarise_chain,
)


def _chain(strikes, volumes, ois, ivs) -> pd.DataFrame:
    return pd.DataFrame({
        "strike": strikes, "volume": volumes,
        "openInterest": ois, "impliedVolatility": ivs,
    })


class TestSummarise:
    def test_aggregates_volume_and_oi(self):
        calls = _chain([90, 100, 110], [10, 20, 30], [100, 200, 300], [0.3, 0.3, 0.3])
        puts = _chain([90, 100, 110], [5, 10, 15], [50, 100, 150], [0.4, 0.4, 0.4])
        snapshot = summarise_chain("T", date(2026, 1, 5), 100.0, calls, puts)
        assert snapshot.call_volume == 60
        assert snapshot.put_volume == 30
        assert snapshot.put_call_volume_ratio == pytest.approx(30 / 90)

    def test_iv_skew_uses_otm_only(self):
        """Egim, PARANIN DISINDAKI opsiyonlarla hesaplanir.

        Paradaki opsiyonlarin IV'si put ve call'da neredeyse aynidir
        (put-call paritesi); onlari katmak egimi sifira dogru seyreltir
        ve gercek carpikligi gizler.
        """
        # OTM call = strike > spot; OTM put = strike < spot.
        calls = _chain([105, 110, 115], [1, 1, 1], [100, 100, 100], [0.30, 0.30, 0.30])
        puts = _chain([85, 90, 95], [1, 1, 1], [100, 100, 100], [0.45, 0.45, 0.45])
        snapshot = summarise_chain("T", date(2026, 1, 5), 100.0, calls, puts)
        assert snapshot.otm_call_iv == pytest.approx(0.30)
        assert snapshot.otm_put_iv == pytest.approx(0.45)
        assert snapshot.iv_skew == pytest.approx(0.15)

    def test_illiquid_contracts_excluded_from_skew(self):
        """Acik pozisyonu dusuk sozlesmenin IV'si GURULTUDUR.

        Tek bir likit olmayan sozlesme, ortalamayi ele gecirip sahte
        bir carpiklik uretir.
        """
        calls = _chain(
            [105, 110, 115, 120],
            [1, 1, 1, 1],
            [100, 100, 100, MIN_OPEN_INTEREST - 1],
            [0.30, 0.30, 0.30, 5.0],   # son sozlesme sacma bir IV
        )
        puts = _chain([85, 90, 95], [1, 1, 1], [100, 100, 100], [0.40, 0.40, 0.40])
        snapshot = summarise_chain("T", date(2026, 1, 5), 100.0, calls, puts)
        assert snapshot.otm_call_iv == pytest.approx(0.30)

    def test_far_strikes_excluded(self):
        """Cok uzak kullanim fiyatlari likit degil, hesaba girmez.

        Uzak sozlesme sacma bir IV tasir (9.0 = %900); elenmezse
        ortalamayi tek basina belirler.
        """
        calls = _chain(
            [105, 110, 112, 300], [1, 1, 1, 1],
            [100, 100, 100, 100], [0.30, 0.30, 0.30, 9.0],
        )
        puts = _chain([85, 90, 95], [1, 1, 1], [100, 100, 100], [0.40, 0.40, 0.40])
        snapshot = summarise_chain("T", date(2026, 1, 5), 100.0, calls, puts)
        assert snapshot.otm_call_iv == pytest.approx(0.30)

    def test_too_few_contracts_gives_zero_iv(self):
        calls = _chain([105], [1], [100], [0.30])
        puts = _chain([95], [1], [100], [0.40])
        snapshot = summarise_chain("T", date(2026, 1, 5), 100.0, calls, puts)
        assert snapshot.iv_skew is None

    def test_zero_spot_rejected(self):
        assert summarise_chain("T", date(2026, 1, 5), 0.0, None, None) is None

    def test_empty_chain_is_safe(self):
        snapshot = summarise_chain("T", date(2026, 1, 5), 100.0, None, None)
        assert snapshot is not None
        assert snapshot.put_call_volume_ratio is None


class TestBookZScore:
    def _book(self, ratios: list[float]) -> OptionsBook:
        book = OptionsBook()
        start = date(2026, 1, 5)
        for i, ratio in enumerate(ratios):
            book.add(OptionsSnapshot(
                ticker="T", day=start + timedelta(days=i), spot=100.0,
                call_volume=(1 - ratio) * 1000, put_volume=ratio * 1000,
                call_open_interest=1000, put_open_interest=1000,
                otm_put_iv=0.4, otm_call_iv=0.3, n_contracts=40,
            ))
        book.sort()
        return book

    def test_needs_history(self):
        assert self._book([0.4] * 10).z_score("T", date(2027, 1, 1)) is None

    def test_spike_detected(self):
        book = self._book([0.30] * 55 + [0.70] * 5)
        z = book.z_score("T", date(2027, 1, 1))
        assert z is not None and z > 1.0

    def test_constant_series_returns_none_not_noise(self):
        """Sabit seride kayan nokta gurultusune BOLUNMEZ.

        Ayni hata kisa hacim modulunde sahte sinyal uretmisti:
        std ~1e-16 cikiyor, `std > 0` kontrolu geciriyor ve anlamsiz
        bir z degeri uretiliyordu.
        """
        assert self._book([0.40] * 70).z_score("T", date(2027, 1, 1)) is None

    def test_is_measurable_gate(self):
        """Yetersiz veriyle olcup 'calismiyor' demek, olcmemekten kotudur."""
        assert not self._book([0.4] * 10).is_measurable()
        assert self._book([0.3 + 0.01 * (i % 5) for i in range(70)]).is_measurable()

    def test_coverage_report(self):
        book = self._book([0.4] * 30)
        coverage = book.coverage()
        assert coverage["tickers"] == 1
        assert coverage["snapshots"] == 30
        assert coverage["days"] == 30
