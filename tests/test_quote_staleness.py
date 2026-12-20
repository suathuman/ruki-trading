"""'Besleme olu' ile 'sembol hareket etmedi' ayni sey DEGILDIR.

YAKALANAN KUSUR (2026-09-11, canli demo):
  Tek bir kontrol vardi: sembolun son kotasyonu 5 saniyeden eskiyse
  islem yok. Bu IKI FARKLI DURUMU ayni sayiyordu:

      besleme olu          -> fiyati BILMIYORUZ
      sembol tick uretmedi -> fiyat DEGISMEDI

  Ikincisi bilginin yoklugu degil, BILGININ KENDISIDIR. Capital.com
  akisi yalnizca fiyat degisince mesaj gonderir; hareket etmeyen bir
  hisse mesaj uretmez.

  OLCULDU: akis saglikliydi — 39 abonelik ayakta, kopmalar 30 saniyede
  toparliyordu. Ama dusuk hacimli semboller dakikalarca tick
  uretmiyordu:

      CMCSA 2004 sn (33 dk)   SPG 1443 sn (24 dk)   STZ 1326 sn

  O gun uretilen redlerin 189'u bu yuzdendi ve sistem TEK ISLEM
  ACAMADI. Kullaniciya yansimasi: "hic adam akilli al sat gene
  yapilmamis."

KURAL: besleme nabzi SIKI (hicbir sembolden mesaj yoksa fiyati
bilmiyoruz), sembol kotasyon yasi GEVSEK ama sinirsiz degil — hizli
bir harekette tick GELIRDI, o yuzden cok eski kotasyon yine supheli.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from src.risk.blackout import BlackoutChecker

MID = datetime(2026, 9, 11, 16, 0, tzinfo=timezone.utc)


@pytest.fixture
def checker(config, calendar):  # noqa: ANN001
    return BlackoutChecker(config.blackouts, calendar)


def _sebepler(checker, **kw):  # noqa: ANN001
    return [r.message for r in checker.check(ticker="AAPL", ts=MID, **kw)]


def test_hareketsiz_sembol_ENGELLENMEZ(checker):
    """ASIL DUZELTME: besleme canliysa sessiz sembol islem gorebilir.

    OLCULEN gercek deger: CMCSA 2004 saniye tick uretmemisti.
    """
    sebepler = _sebepler(
        checker,
        data_age_seconds=2004.0,      # sembol 33 dk sessiz
        feed_silence_seconds=0.5,     # ama besleme CANLI
        max_staleness_seconds=5.0,
        max_quote_age_seconds=3600.0,
    )
    assert not any("eski" in r or "sessiz" in r for r in sebepler), (
        f"canli beslemede hareketsiz sembol engellendi: {sebepler}"
    )


def test_olu_besleme_ENGELLER(checker):
    """Hicbir sembolden mesaj gelmiyorsa fiyati gercekten bilmiyoruz."""
    sebepler = _sebepler(
        checker,
        data_age_seconds=1.0,         # sembol sozde taze
        feed_silence_seconds=120.0,   # ama besleme OLU
        max_staleness_seconds=5.0,
        max_quote_age_seconds=900.0,
    )
    assert any("BESLEME" in r for r in sebepler), (
        "besleme sustu ama islem engellenmedi — fiyati bilmeden emir gider"
    )


def test_cok_eski_kotasyon_YINE_engellenir(checker):
    """Gevseklik sinirsizlik degil.

    Hizli bir harekette tick GELIRDI; saatlerdir hic tick yoksa o
    kotasyon artik piyasa olmayabilir.
    """
    sebepler = _sebepler(
        checker,
        data_age_seconds=5000.0,
        feed_silence_seconds=0.5,
        max_staleness_seconds=5.0,
        max_quote_age_seconds=900.0,
    )
    assert any("kotasyon" in r for r in sebepler)


def test_ust_sinir_verilmezse_ESKI_davranis(checker):
    """Geriye donuk uyum: `max_quote_age_seconds` yoksa tek esik."""
    sebepler = _sebepler(
        checker, data_age_seconds=30.0, max_staleness_seconds=5.0,
    )
    assert any("veri" in r for r in sebepler)


def test_akis_yoksa_kapi_UYGULANMAZ(checker):
    """Mock broker ve backtest: fiyat deterministik, tazelik kavrami yok."""
    sebepler = _sebepler(checker, data_age_seconds=None, feed_silence_seconds=None)
    assert not any("eski" in r or "sessiz" in r for r in sebepler)
