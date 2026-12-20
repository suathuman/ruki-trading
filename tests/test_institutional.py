"""13F kurumsal pozisyon testleri.

En kritik alan CUSIP ESLEMESI. 13F menkul kiymetleri CUSIP ile
tanimlar; CUSIP lisansli veridir ve ucretsiz ticker eslemesi yoktur.
Esleme sirket ADLARINDAN kesfedilir ve yanlis esleme, YANLIS SIRKETIN
verisini kullanmak demektir — sessizce ve fark edilmeden.
"""

from __future__ import annotations

from datetime import date

import pytest

from src.data.institutional import (
    MIN_HOLDERS_FOR_SIGNAL, QuarterSnapshot, accumulation_score,
    build_cusip_map, is_equity_class, normalise_name, option_skew,
    strip_jurisdiction,
)


class TestNameNormalisation:
    @pytest.mark.parametrize("raw,expected", [
        ("Apple Inc.", "APPLE"),
        ("MICROSOFT CORP", "MICROSOFT"),
        ("3M CO", "3M"),
        ("The Home Depot, Inc.", "HOME DEPOT"),
    ])
    def test_strips_noise(self, raw, expected):
        assert normalise_name(raw) == expected

    def test_share_class_preserved(self):
        """Hisse sinifi KORUNUR — A ve C farkli CUSIP'lerdir.

        Birlestirmek iki ayri menkul kiymeti tek sayardi.
        """
        assert normalise_name("ALPHABET INC CLASS A") == "ALPHABET A"
        assert normalise_name("ALPHABET INC CL C") == "ALPHABET C"
        assert normalise_name("ALPHABET INC CL A") == normalise_name("ALPHABET INC CLASS A")

    def test_suffix_stripped_from_anywhere_not_just_end(self):
        """Gurultu kelimeleri her yerden atilmali.

        Ilk yazimda yalnizca SONDAN atiliyordu; "ALPHABET INC CLASS A"
        sonundaki "A" sonek listesinde olmadigi icin dongu duruyor,
        INC ve CLASS hic temizlenmiyordu.
        """
        assert normalise_name("ALPHABET INC CLASS A") == "ALPHABET A"

    @pytest.mark.parametrize("raw,expected", [
        ("WELLS FARGO & COMPANY/MN", "WELLS FARGO"),
        ("ARM HOLDINGS PLC /UK", "ARM"),
        ("BANK OF MONTREAL /CAN/", "BANK OF MONTREAL"),
        ("CHARTER COMMUNICATIONS, INC. /MO/", "CHARTER COMMUNICATIONS"),
    ])
    def test_jurisdiction_suffix_removed(self, raw, expected):
        """SEC adlarindaki "/XX/" eki 13F'te YOKTUR.

        Atilmazsa "MN", "UK" birer kelime gibi normalize edilir ve
        eslesme imkansizlasir. Olculdu: bu ek yuzunden 74 sembol hic
        eslesmiyordu.
        """
        assert normalise_name(raw) == expected

    def test_strip_jurisdiction_leaves_normal_names(self):
        assert strip_jurisdiction("APPLE INC") == "APPLE INC"


class TestEquityClassFilter:
    @pytest.mark.parametrize("title,is_equity", [
        ("COM", True), ("COM CL A", True), ("SHS", True), ("ADR", True),
        ("NOTE 3.25% 2029", False), ("PFD SER A", False),
        ("WT EXP 01/2026", False), ("CVT NOTE", False),
    ])
    def test_non_equity_excluded(self, title, is_equity):
        """Tahvil/imtiyazli/warrant kayitlari ELENMELI.

        Ayni ihracci adi altinda bunlar da bulunur; elenmezse bir
        sirket adi bes CUSIP'e eslesir, BELIRSIZ sayilir ve atilir.
        Olculdu: 1.119 sembolun 801'i tam bu yuzden atlaniyordu;
        filtre eklenince esleme 176'dan 986'ya cikti.
        """
        assert is_equity_class(title) is is_equity


class TestCusipMap:
    def test_exact_match(self):
        issuers = {"APPLE": {"037833100"}}
        assert build_cusip_map(issuers, {"AAPL": "Apple Inc."}) == {"AAPL": "037833100"}

    def test_prefix_match(self):
        """13F adlari ek tasiyabilir ("APPLE COMPUTER")."""
        issuers = {"APPLE COMPUTER": {"037833100"}}
        assert build_cusip_map(issuers, {"AAPL": "Apple Inc."}) == {"AAPL": "037833100"}

    def test_ambiguous_prefix_rejected(self):
        """Genel bir onek onlarca sirkete uyar — ZORLANMAZ.

        "AMERICAN" yuzlerce sirkete uyar; birini secmek yanlis
        sirketin verisini kullanmak demektir.
        """
        issuers = {
            "AMERICAN AIRLINES": {"02376R102"},
            "AMERICAN EXPRESS": {"025816109"},
        }
        assert build_cusip_map(issuers, {"X": "American"}) == {}

    def test_ambiguity_resolved_by_holder_count(self):
        """Ana hisse sinifi, ezici cogunlukla tutulan olandir."""
        issuers = {"ACME": {"MAIN00000", "OLD000000"}}
        holders = {"MAIN00000": 500, "OLD000000": 3}
        result = build_cusip_map(issuers, {"ACME": "Acme Corp"}, holders)
        assert result == {"ACME": "MAIN00000"}

    def test_close_holder_counts_stay_ambiguous(self):
        """Baraj basa bassa SECIM YAPILMAZ.

        Iki sinif benzer sayida fon tarafindan tutuluyorsa hangisinin
        'ana' oldugu belli degildir; tahmin etmek yanlis veri riskidir.
        """
        issuers = {"ACME": {"AAA000000", "BBB000000"}}
        holders = {"AAA000000": 100, "BBB000000": 90}
        assert build_cusip_map(issuers, {"ACME": "Acme Corp"}, holders) == {}

    def test_no_holder_counts_keeps_ambiguous_unmapped(self):
        issuers = {"ACME": {"AAA000000", "BBB000000"}}
        assert build_cusip_map(issuers, {"ACME": "Acme Corp"}) == {}


class TestAccumulationScore:
    def _snapshot(self, holders: int, shares: float, when: date) -> QuarterSnapshot:
        snapshot = QuarterSnapshot(period_end=when, filed_date=when)
        snapshot.holders["C1"] = holders
        snapshot.shares["C1"] = shares
        return snapshot

    def test_growth_is_positive(self):
        previous = self._snapshot(100, 1_000_000, date(2024, 3, 31))
        current = self._snapshot(130, 1_300_000, date(2024, 6, 30))
        assert accumulation_score(current, previous, "C1") > 0

    def test_distribution_is_negative(self):
        previous = self._snapshot(130, 1_300_000, date(2024, 3, 31))
        current = self._snapshot(100, 1_000_000, date(2024, 6, 30))
        assert accumulation_score(current, previous, "C1") < 0

    def test_thin_coverage_rejected(self):
        """Az fon tutan hissede degisim GURULTUDUR."""
        previous = self._snapshot(2, 1000, date(2024, 3, 31))
        current = self._snapshot(4, 2000, date(2024, 6, 30))
        assert accumulation_score(current, previous, "C1") is None

    def test_combines_holders_and_shares(self):
        """Tek bir dev fonun pozisyonu ikiye katlamasi, elli fonun
        cikmasini MASKELEMEMELI."""
        previous = self._snapshot(100, 1_000_000, date(2024, 3, 31))
        # Fon sayisi yariya dustu ama hisse sayisi ikiye katlandi.
        current = self._snapshot(50, 2_000_000, date(2024, 6, 30))
        score = accumulation_score(current, previous, "C1")
        # Iki bilesen birbirini dengeler; tek basina hisse sayisi
        # kullanilsaydi guclu pozitif cikardi.
        assert score is not None and abs(score) < 0.3

    def test_missing_previous_returns_none(self):
        previous = QuarterSnapshot(period_end=date(2024, 3, 31), filed_date=date(2024, 3, 31))
        current = self._snapshot(100, 1_000_000, date(2024, 6, 30))
        assert accumulation_score(current, previous, "C1") is None


class TestOptionSkew:
    def _snapshot(self, puts: float, calls: float) -> QuarterSnapshot:
        snapshot = QuarterSnapshot(period_end=date(2024, 6, 30), filed_date=date(2024, 8, 14))
        snapshot.puts["C1"] = puts
        snapshot.calls["C1"] = calls
        return snapshot

    def test_all_calls_is_plus_one(self):
        assert option_skew(self._snapshot(0, 1000), "C1") == pytest.approx(1.0)

    def test_all_puts_is_minus_one(self):
        assert option_skew(self._snapshot(1000, 0), "C1") == pytest.approx(-1.0)

    def test_balanced_is_zero(self):
        assert option_skew(self._snapshot(500, 500), "C1") == pytest.approx(0.0)

    def test_no_options_returns_none(self):
        assert option_skew(self._snapshot(0, 0), "C1") is None
