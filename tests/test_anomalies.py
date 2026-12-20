"""Muhasebe anomalisi testleri.

EN KRITIK TEST GRUBU: look-ahead. Bu anomalilerde en kolay yapilan
hata, mali donem sonu tarihini "bilgi tarihi" sanmaktir. 31 Aralik
bilancosu Subat-Mart'ta yayinlanir; Ocak'ta o veriyle islem yapmak
gelecegi bilmektir ve backtest'i tamamen uydurma yapar.
"""

from __future__ import annotations

from datetime import date

import pytest

from src.analysis.anomalies import (
    ANOMALY_DIRECTION,
    CLIP,
    accruals,
    asset_growth,
    compute_all,
    cross_sectional_ranks,
    gross_profitability,
    net_issuance,
)
from src.data.xbrl_facts import FactBook, InstantFact, PeriodFact


def _period(concept: str, value: float, year: int, filed_month: int = 3) -> PeriodFact:
    return PeriodFact(
        ticker="TEST", concept=concept, value=value,
        period_start=date(year, 1, 1), period_end=date(year, 12, 31),
        filed=date(year + 1, filed_month, 1), fiscal_year=year, form="10-K",
    )


def _instant(concept: str, value: float, year: int, filed_month: int = 3) -> InstantFact:
    return InstantFact(
        ticker="TEST", concept=concept, value=value,
        as_of=date(year, 12, 31), filed=date(year + 1, filed_month, 1),
        fiscal_year=year, form="10-K",
    )


def _book(**kwargs) -> FactBook:
    book = FactBook(ticker="TEST")
    for concept, facts in kwargs.items():
        if facts and isinstance(facts[0], PeriodFact):
            book.periods[concept] = facts
        else:
            book.instants[concept] = facts
    return book


class TestLookAhead:
    """Mali donem sonu != bilgi tarihi."""

    def test_fact_not_visible_before_filing(self):
        """31 Aralik bilancosu, 1 Mart'ta sunulduysa Ocak'ta GORULMEZ."""
        book = _book(
            assets=[_instant("assets", 100e6, 2020), _instant("assets", 150e6, 2021)],
        )
        # 2022-01-15: 2021 bilancosu henuz sunulmamis (2022-03-01).
        january = book.visible_at(date(2022, 1, 15))
        assert len(january.instants_sorted("assets")) == 1

        april = book.visible_at(date(2022, 4, 1))
        assert len(april.instants_sorted("assets")) == 2

    def test_asset_growth_respects_filing_date(self):
        """Sunulmamis veriyle buyume hesaplanamaz."""
        book = _book(
            assets=[_instant("assets", 100e6, 2020), _instant("assets", 150e6, 2021)],
        )
        # Ocak'ta yalnizca bir kayit gorunur -> buyume hesaplanamaz.
        assert asset_growth(book, before=date(2022, 1, 15)) is None
        # Nisan'da iki kayit gorunur -> %50 buyume.
        result = asset_growth(book, before=date(2022, 4, 1))
        assert result is not None
        assert result.value == pytest.approx(0.5)

    def test_known_at_is_filing_not_period_end(self):
        """`known_at`, donem sonu degil SUNULMA tarihi olmali."""
        book = _book(
            assets=[_instant("assets", 100e6, 2020), _instant("assets", 150e6, 2021)],
        )
        result = asset_growth(book)
        assert result is not None
        assert result.known_at == date(2022, 3, 1)
        assert result.as_of == date(2021, 12, 31)
        assert result.known_at > result.as_of


class TestAccruals:
    def test_accruals_uses_average_assets(self):
        """Payda ORTALAMA varlik olmali, donem sonu degil.

        Donem sonu varlikla bolmek, hizli buyuyen sirketlerde
        tahakkuku sistematik kucultur ve anomaliyi varlik buyumesiyle
        karistirir — iki ayri sinyali birbirine bulastirir.
        """
        book = _book(
            net_income=[_period("net_income", 20e6, 2021)],
            operating_cash_flow=[_period("operating_cash_flow", 10e6, 2021)],
            assets=[_instant("assets", 100e6, 2020), _instant("assets", 200e6, 2021)],
        )
        result = accruals(book)
        assert result is not None
        # (20 - 10) / ((200 + 100) / 2) = 10 / 150
        assert result.value == pytest.approx(10 / 150)

    def test_mismatched_periods_rejected(self):
        """Farkli donemlerin kar ve nakit akisi birlestirilmez."""
        book = _book(
            net_income=[_period("net_income", 20e6, 2021)],
            operating_cash_flow=[_period("operating_cash_flow", 10e6, 2020)],
            assets=[_instant("assets", 100e6, 2021)],
        )
        assert accruals(book) is None

    def test_tiny_denominator_rejected(self):
        """1 M$ altinda bilanco ile oran hesaplanmaz — patlar."""
        book = _book(
            net_income=[_period("net_income", 1e3, 2021)],
            operating_cash_flow=[_period("operating_cash_flow", 1e2, 2021)],
            assets=[_instant("assets", 1e3, 2021)],
        )
        assert accruals(book) is None


class TestNetIssuance:
    def test_buyback_is_negative_issuance(self):
        book = _book(
            shares_outstanding=[
                _instant("shares_outstanding", 1000e6, 2020),
                _instant("shares_outstanding", 900e6, 2021),
            ],
        )
        result = net_issuance(book)
        assert result is not None
        assert result.value == pytest.approx(-0.1)
        # Geri alim beklentiye gore IYIDIR (yon -1 ile carpilinca +).
        assert result.signed_value > 0

    def test_issuance_is_penalised(self):
        book = _book(
            shares_outstanding=[
                _instant("shares_outstanding", 1000e6, 2020),
                _instant("shares_outstanding", 1200e6, 2021),
            ],
        )
        result = net_issuance(book)
        assert result.signed_value < 0


class TestGrossProfitability:
    def test_computes_novy_marx_ratio(self):
        book = _book(
            revenue=[_period("revenue", 500e6, 2021)],
            cogs=[_period("cogs", 300e6, 2021)],
            assets=[_instant("assets", 1000e6, 2021)],
        )
        result = gross_profitability(book)
        assert result is not None
        assert result.value == pytest.approx(0.2)
        assert result.signed_value > 0  # yuksek karlilik = iyi


class TestClipping:
    def test_extreme_values_are_clipped(self):
        """Kucuk paydali sirketler siralamayi ele geciremez."""
        book = _book(
            assets=[_instant("assets", 2e6, 2020), _instant("assets", 2000e6, 2021)],
        )
        result = asset_growth(book)
        assert result is not None
        assert abs(result.value) <= CLIP


class TestCrossSectionalRanks:
    def test_ranks_normalise_direction(self):
        """1.0 her anomalide 'en iyi' olmali — yon normalize edilmis.

        Tahakkukta en iyi = EN DUSUK, karlilikta en iyi = EN YUKSEK.
        Siralama bu farki yutmali ki sinyaller birlestirilebilsin.
        """
        from src.analysis.anomalies import AnomalyValue

        low_accrual = AnomalyValue("A", "accruals", -0.1, date(2021, 12, 31), date(2022, 3, 1))
        high_accrual = AnomalyValue("B", "accruals", 0.2, date(2021, 12, 31), date(2022, 3, 1))
        ranks = cross_sectional_ranks([low_accrual, high_accrual])
        assert ranks["A"] == 1.0  # dusuk tahakkuk = en iyi
        assert ranks["B"] == 0.0

    def test_empty_input(self):
        assert cross_sectional_ranks([]) == {}


class TestComputeAll:
    def test_partial_data_returns_what_it_can(self):
        """Eksik veri hata degil — hesaplanabileni dondurur."""
        book = _book(
            assets=[_instant("assets", 100e6, 2020), _instant("assets", 150e6, 2021)],
        )
        result = compute_all(book)
        assert "asset_growth" in result
        assert "accruals" not in result  # net kar yok

    def test_all_anomalies_have_direction(self):
        from src.analysis.anomalies import ANOMALY_FUNCTIONS

        for name in ANOMALY_FUNCTIONS:
            assert name in ANOMALY_DIRECTION
            assert ANOMALY_DIRECTION[name] in (-1, 1)
