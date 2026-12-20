"""Form 4 iceriden islem testleri.

Iki kritik alan:
  1. Hangi islemlerin SINYAL sayildigi (yalnizca acik piyasa alimi)
  2. Bozuk SEC verisinin elenmesi (SEC bu alanlari dogrulamaz)
"""

from __future__ import annotations

from datetime import date

import pytest

from src.data.insider import (
    InsiderBook,
    InsiderTransaction,
    form4_document_url,
    is_plausible,
    parse_form4,
    validate_against_market,
)

FORM4_XML = """<?xml version="1.0"?>
<ownershipDocument>
  <issuer>
    <issuerCik>0000320193</issuerCik>
    <issuerTradingSymbol>TEST</issuerTradingSymbol>
  </issuer>
  <reportingOwner>
    <reportingOwnerId><rptOwnerName>Dogru Kisi</rptOwnerName></reportingOwnerId>
    <reportingOwnerRelationship>
      <isDirector>1</isDirector>
      <isOfficer>1</isOfficer>
      <officerTitle>Chief Executive Officer</officerTitle>
    </reportingOwnerRelationship>
  </reportingOwner>
  <nonDerivativeTable>
    <nonDerivativeTransaction>
      <transactionDate><value>2024-05-10</value></transactionDate>
      <transactionCoding><transactionCode>P</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>1000</value></transactionShares>
        <transactionPricePerShare><value>50.25</value></transactionPricePerShare>
      </transactionAmounts>
      <postTransactionAmounts>
        <sharesOwnedFollowingTransaction><value>5000</value></sharesOwnedFollowingTransaction>
      </postTransactionAmounts>
    </nonDerivativeTransaction>
    <nonDerivativeTransaction>
      <transactionDate><value>2024-05-11</value></transactionDate>
      <transactionCoding><transactionCode>M</transactionCode></transactionCoding>
      <transactionAmounts>
        <transactionShares><value>9999</value></transactionShares>
        <transactionPricePerShare><value>1.00</value></transactionPricePerShare>
      </transactionAmounts>
    </nonDerivativeTransaction>
  </nonDerivativeTable>
</ownershipDocument>
"""


class TestParsing:
    def test_extracts_both_transactions(self):
        txns = parse_form4(FORM4_XML, "TEST", date(2024, 5, 12))
        assert len(txns) == 2

    def test_open_market_buy_identified(self):
        buy = parse_form4(FORM4_XML, "TEST", date(2024, 5, 12))[0]
        assert buy.is_open_market_buy
        assert buy.shares == 1000
        assert buy.price_per_share == pytest.approx(50.25)
        assert buy.value_usd == pytest.approx(50_250)

    def test_option_exercise_is_mechanical_not_a_buy(self):
        """Opsiyon kullanimi (M) ALIM DEGILDIR.

        Bir fiyat karari icermez — vade karari icerir. Alim saymak
        sinyali gurultuye bogar cunku M islemleri P'den cok daha siktir.
        """
        exercise = parse_form4(FORM4_XML, "TEST", date(2024, 5, 12))[1]
        assert not exercise.is_open_market_buy
        assert exercise.is_mechanical

    def test_senior_title_detected(self):
        buy = parse_form4(FORM4_XML, "TEST", date(2024, 5, 12))[0]
        assert buy.is_senior

    def test_ownership_increase(self):
        """5000 sonrasi 1000 alim -> onceki 4000, artis %25."""
        buy = parse_form4(FORM4_XML, "TEST", date(2024, 5, 12))[0]
        assert buy.ownership_increase_pct == pytest.approx(0.25)

    def test_broken_xml_returns_empty_not_raise(self):
        """Bozuk belge akisi KESMEZ — EDGAR'da 20 yillik bicim var."""
        assert parse_form4("<bu xml degil", "TEST", date(2024, 1, 1)) == []
        assert parse_form4("", "TEST", date(2024, 1, 1)) == []


class TestDocumentUrl:
    def test_xsl_prefix_is_stripped(self):
        """XSL oneki soyulmali — yoksa HTML gelir ve SESSIZCE bos doner.

        Bu gercek bir hataydi: submissions JSON'u primaryDocument olarak
        'xslF345X06/form4.xml' verir; o adres insan icin uretilmis HTML
        render'idir. XML ayristiricisi ondan sifir islem cikarir ve
        HATA DA VERMEZ. Tum toplama sessizce bos sonuc uretiyordu.
        """
        url = form4_document_url("0000320193", "0001234567-24-000123", "xslF345X06/form4.xml")
        assert "xslF345X06" not in url
        assert url.endswith("/form4.xml")

    def test_accession_dashes_removed(self):
        url = form4_document_url("320193", "0001234567-24-000123", "form4.xml")
        assert "000123456724000123" in url
        assert "-" not in url.rsplit("/", 2)[1]


class TestPlausibility:
    @pytest.mark.parametrize(
        "price,shares,ok",
        [
            (50.0, 1000, True),
            (200_000_000.0, 20_000_000, False),   # GOBI: gercek bozuk kayit
            (29_326_030.0, 244_383_591, False),   # REEMF: gercek bozuk kayit
            (0.0, 1000, False),
            (50.0, 0, False),
        ],
    )
    def test_filters_filing_errors(self, price, shares, ok):
        """SEC bu alanlari DOGRULAMAZ; dosyalayan ne yazdiysa yayinlanir.

        Olculen: 246.622 alimin toplami 40 KATRILYON dolar cikti —
        dunyadaki tum servetin ~400 katı. 281 bozuk kayit temizlenince
        167 milyar dolara indi.
        """
        row = {"price": price, "shares": shares, "value_usd": price * shares}
        assert is_plausible(row) is ok

    def test_market_validation_rejects_decimal_errors(self):
        """Piyasa fiyatiyla karsilastirma, aralik filtresinin kacirdigi
        ince hatalari yakalar (45 $ yerine 4.50 $ yazmak gibi)."""
        rows = [
            {"ticker": "A", "trans_date": "2024-05-10", "price": 50.0,
             "shares": 100, "value_usd": 5000},
            {"ticker": "A", "trans_date": "2024-05-10", "price": 5.0,
             "shares": 100, "value_usd": 500},
        ]
        clean, stats = validate_against_market(rows, lambda t, d: 50.0)
        assert stats["price_mismatch"] == 1
        assert len(clean) == 1
        assert clean[0]["price"] == 50.0

    def test_unverifiable_rows_are_kept_not_dropped(self):
        """Fiyat verisi olmayan sembol ATILMAZ.

        Evrenimiz disindaki bir sirketi dogrulayamamak, o kaydin
        hatali oldugu anlamina gelmez.
        """
        rows = [{"ticker": "YOK", "trans_date": "2024-05-10", "price": 50.0,
                 "shares": 100, "value_usd": 5000}]
        clean, stats = validate_against_market(rows, lambda t, d: None)
        assert len(clean) == 1
        assert stats["unverified"] == 1


class TestClusterScore:
    def _txn(self, name: str, day: date, senior: bool = False) -> InsiderTransaction:
        return InsiderTransaction(
            ticker="TEST", cik="1", insider_name=name, is_director=True,
            is_officer=senior, is_ten_percent_owner=False,
            officer_title="Chief Executive Officer" if senior else "Director",
            transaction_code="P", transaction_date=day, filed_date=day,
            shares=1000, price_per_share=50.0, shares_owned_after=5000,
        )

    def test_multiple_buyers_score_higher(self):
        """Kume alimi tek alimdan gucludur — literaturdeki ana bulgu."""
        when = date(2024, 6, 1)
        single = InsiderBook([self._txn("A", date(2024, 5, 1))])
        cluster = InsiderBook([
            self._txn("A", date(2024, 5, 1)),
            self._txn("B", date(2024, 5, 5)),
            self._txn("C", date(2024, 5, 9)),
        ])
        assert cluster.cluster_score("TEST", when)["score"] > single.cluster_score("TEST", when)["score"]

    def test_same_person_twice_is_one_buyer(self):
        """Ayni kisinin iki alimi KUME degildir."""
        book = InsiderBook([
            self._txn("A", date(2024, 5, 1)),
            self._txn("A", date(2024, 5, 8)),
        ])
        result = book.cluster_score("TEST", date(2024, 6, 1))
        assert result["n_buyers"] == 1
        assert result["n_transactions"] == 2

    def test_outside_window_excluded(self):
        book = InsiderBook([self._txn("A", date(2023, 1, 1))])
        assert book.cluster_score("TEST", date(2024, 6, 1), window_days=90) is None

    def test_small_buys_filtered(self):
        """Cok kucuk alimlar sembolik olabilir; esik altinda sayilmaz."""
        txn = InsiderTransaction(
            ticker="TEST", cik="1", insider_name="A", is_director=True,
            is_officer=False, is_ten_percent_owner=False, officer_title="",
            transaction_code="P", transaction_date=date(2024, 5, 1),
            filed_date=date(2024, 5, 1), shares=10, price_per_share=1.0,
            shares_owned_after=100,
        )
        book = InsiderBook([txn])
        assert book.cluster_score("TEST", date(2024, 6, 1), min_value_usd=25_000) is None

    def test_only_buys_counted(self):
        """Satislar sinyal DEGILDIR — cesitlendirme/vergi sebepleri var."""
        sell = InsiderTransaction(
            ticker="TEST", cik="1", insider_name="A", is_director=True,
            is_officer=False, is_ten_percent_owner=False, officer_title="",
            transaction_code="S", transaction_date=date(2024, 5, 1),
            filed_date=date(2024, 5, 1), shares=1000, price_per_share=50.0,
            shares_owned_after=1000,
        )
        assert InsiderBook([sell]).buys() == []
