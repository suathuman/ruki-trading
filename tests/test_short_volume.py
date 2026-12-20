"""FINRA kisa satis hacmi testleri.

Ana risk bu modulde KAVRAM KARISIKLIGI: kisa HACIM (akis) ile kisa
ILGI (stok) farkli seylerdir ve karistirmak yorumu tersine cevirebilir.
Testler, modulun akisi olctugunu ve sembol-ici normalize ettigini
korur.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from src.data.short_volume import (
    MIN_HISTORY_DAYS,
    ShortVolumeBook,
    ShortVolumeDay,
    parse_daily_file,
    trading_days,
)

SAMPLE = """Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market
20250602|A|465874|100|703318|B,Q,N
20250602|AA|1260393|100|3451219|B,Q,N
20250602|BOZUK|abc|0|xyz|Q
20250602|SIFIR|100|0|0|Q
"""


class TestParsing:
    def test_parses_valid_rows(self):
        rows = parse_daily_file(SAMPLE)
        assert len(rows) == 2
        assert {r.ticker for r in rows} == {"A", "AA"}

    def test_ratio(self):
        row = next(r for r in parse_daily_file(SAMPLE) if r.ticker == "AA")
        assert row.ratio == pytest.approx(1260393 / 3451219)

    def test_broken_rows_skipped_not_raised(self):
        """Bozuk satir tum dosyayi dusurmez."""
        assert all(r.ticker not in ("BOZUK", "SIFIR") for r in parse_daily_file(SAMPLE))

    def test_header_skipped(self):
        assert all(r.ticker != "Symbol" for r in parse_daily_file(SAMPLE))

    def test_empty_input(self):
        assert parse_daily_file("") == []


class TestZScore:
    def _book(self, ratios: list[float], ticker: str = "T") -> ShortVolumeBook:
        book = ShortVolumeBook()
        start = date(2024, 1, 1)
        book.add_many([
            ShortVolumeDay(ticker, start + timedelta(days=i), r * 1_000_000, 1_000_000)
            for i, r in enumerate(ratios)
        ])
        book.sort()
        return book

    def test_needs_minimum_history(self):
        book = self._book([0.4] * (MIN_HISTORY_DAYS - 5))
        assert book.z_score("T", date(2025, 1, 1)) is None

    def test_flat_series_has_no_deviation(self):
        """Sabit oranda sapma tanimsizdir — None doner, 0 degil.

        0 dondurmek 'sapma yok' demektir ve sembolu siralamanin
        ortasina koyar; oysa dogru davranis onu siralamaya HIC
        almamaktir.
        """
        book = self._book([0.4] * 80)
        assert book.z_score("T", date(2025, 1, 1)) is None

    def test_recent_spike_gives_positive_z(self):
        ratios = [0.30] * 70 + [0.60] * 5
        book = self._book(ratios)
        z = book.z_score("T", date(2025, 1, 1))
        assert z is not None and z > 1.0

    def test_normalisation_is_within_symbol(self):
        """Yapisal olarak yuksek kisa hacimli sembol CEZALANDIRILMAZ.

        Bazi sembollerde kisa hacim surekli yuksektir (ETF arbitraji,
        donusturulebilir tahvil hedge'i). Ham oran kullanilsa bunlar
        hep 'kotu' dilimde kalirdi — bu sinyal degil, sembol secimi olur.
        """
        high = self._book([0.70] * 75, "YUKSEK")
        low = self._book([0.20] * 75, "DUSUK")
        # Ikisi de kendi icinde sabit -> ikisi de None (sapma yok).
        assert high.z_score("YUKSEK", date(2025, 1, 1)) is None
        assert low.z_score("DUSUK", date(2025, 1, 1)) is None

    def test_look_ahead_blocked(self):
        """Gelecekteki gunler sapmaya GIRMEZ."""
        ratios = [0.30] * 70 + [0.90] * 10
        book = self._book(ratios)
        start = date(2024, 1, 1)
        # 70. gunde henuz sicrama olmamis.
        early = book.z_score("T", start + timedelta(days=69))
        late = book.z_score("T", start + timedelta(days=79))
        assert late is not None
        if early is not None:
            assert late > early

    def test_low_volume_days_excluded(self):
        """Cok dusuk hacimli gunde oran guvenilir degil."""
        book = ShortVolumeBook()
        book.add_many([ShortVolumeDay("T", date(2024, 1, 1), 50, 100)])
        assert "T" not in book.series or not book.series["T"]


class TestTradingDays:
    def test_excludes_weekends(self):
        days = trading_days(date(2025, 6, 2), date(2025, 6, 8))
        assert len(days) == 5
        assert all(d.weekday() < 5 for d in days)

    def test_single_day(self):
        assert trading_days(date(2025, 6, 2), date(2025, 6, 2)) == [date(2025, 6, 2)]


class TestFloatingPointGuard:
    """Kayan nokta gurultusunun sahte sinyal uretmesine karsi."""

    def test_constant_series_std_is_noise_not_signal(self):
        """Sabit seride std ~1e-16 cikar; buna bolmek sahte sinyal uretir.

        Olculen: sabit 0.70 serisi z = -0.99 veriyordu — hicbir bilgi
        tasimayan bir seri, guclu bir sinyal gibi. `std > 0` kontrolu
        bunu gecirir; anlamli bir esik gerekir.
        """
        import numpy as np

        ratios = np.array([0.70] * 60)
        assert 0 < ratios.std(ddof=1) < 1e-10, "gurultu beklendigi gibi degil"

        book = ShortVolumeBook()
        start = date(2024, 1, 1)
        book.add_many([
            ShortVolumeDay("T", start + timedelta(days=i), 0.70 * 1_000_000, 1_000_000)
            for i in range(75)
        ])
        book.sort()
        assert book.z_score("T", date(2025, 1, 1)) is None

    def test_genuinely_varying_series_still_works(self):
        """Esik, GERCEK degiskenligi bastirmamali."""
        book = ShortVolumeBook()
        start = date(2024, 1, 1)
        ratios = [0.30 + 0.05 * (i % 7) for i in range(70)] + [0.80] * 5
        book.add_many([
            ShortVolumeDay("T", start + timedelta(days=i), r * 1_000_000, 1_000_000)
            for i, r in enumerate(ratios)
        ])
        book.sort()
        z = book.z_score("T", date(2025, 1, 1))
        assert z is not None and z > 1.0
