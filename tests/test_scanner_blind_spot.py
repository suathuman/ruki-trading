"""Tarayici, stratejinin ateslediği sembolu DUSURMEZ.

YAKALANAN KOR NOKTA (2026-09-11, canli demo):
  `Scanner` 195 sembolu skorluyor ve ilk 40'i aliyor. Skor fonksiyonu
  hacim, ADX, volatilite ve son harekete bakiyor — bunlarin HICBIRI
  acik olan stratejinin baktigi seyle ilgili degil.

  Olculen sonuc: earnings_drift'in en guclu adayi ROST (SUE +4.89)
  skor siralamasinda 158/190'da kaldi, ilk 40'a giremedi ve HIC
  DEGERLENDIRILMEDI. Sistem 195 sembol tariyor, tek aktif stratejiyle
  ALAKASIZ olcutlerle 40'a iniyor, o stratejinin en iyi adayini hic
  gormuyordu.

  En kotu yani SESSIZ olmasiydi: ROST elenmedi, GORULMEDI. Hicbir log
  satiri "bakmadim" demiyordu. Borsa acildiktan sonra 12 tarama turu
  gecti ve tek bir degerlendirme kaydi yoktu.

COZUM tarayiciya kazanc bilgisi GOMMEK degil: cagiran taraf "hangi
semboller strateji ilgisi cekiyor" bilgisini verir, tarayici onlari
korur. Kural boylece gelecekteki her strateji icin de calisir.
"""

from __future__ import annotations

import pandas as pd
import pytest

from src.config.schema import Regime
from src.core.types import MarketContext
from src.data.scanner import Scanner


def _ctx(ticker: str, *, rel_volume: float, adx: float) -> MarketContext:
    """Skoru KONTROL EDILEBILIR baglam."""
    row = pd.Series({
        "rel_volume": rel_volume, "adx": adx,
        "atr_pct": 0.01, "ret_5": 0.0, "atr_14": 2.0,
    })
    return MarketContext(
        ticker=ticker, ts=pd.Timestamp("2026-09-11", tz="UTC").to_pydatetime(),
        decision=row, regime=Regime.RANGE, reference_price=100.0, extras={},
    )


@pytest.fixture
def scanner(config):  # noqa: ANN001
    return Scanner(config.universe)


def _contexts(n: int) -> dict[str, MarketContext]:
    """n tane YUKSEK skorlu doldurucu + 1 tane DUSUK skorlu 'ROST'."""
    out = {f"DOLGU{i:03d}": _ctx(f"DOLGU{i:03d}", rel_volume=3.0, adx=50.0) for i in range(n)}
    out["ROST"] = _ctx("ROST", rel_volume=0.649, adx=8.0)   # olculen gercek degerler
    return out


def test_kor_nokta_YENIDEN_URETILIR(scanner, config):
    """Once arizanin kendisi: strateji ilgisi verilmezse ROST dusuyor."""
    contexts = _contexts(config.universe.max_symbols_streamed + 20)

    secilen = {c.ticker for c in scanner.scan(contexts)}

    assert "ROST" not in secilen, (
        "bu test arizayi yeniden uretmeli — uretemiyorsa dolgu sembolleri "
        "yeterince yuksek skorlu degil"
    )


def test_strateji_ilgisi_sembolu_KURTARIR(scanner, config):
    """ASIL DUZELTME: strateji ateslediyse sembol listede kalir."""
    contexts = _contexts(config.universe.max_symbols_streamed + 20)

    secilen = {c.ticker for c in scanner.scan(contexts, strategy_interest={"ROST"})}

    assert "ROST" in secilen, (
        "strateji sinyal uretti ama sembol aday listesinden dustu — "
        "sistem kendi sinyaline kor"
    )


def test_ilgi_cekenler_limiti_asarsa_HEPSI_tutulur(scanner, config):
    """Sabitlenmis sembolu dusurmek bizi kor noktaya geri goturur.

    Broker aboneligi reddedebilir ve bu GORUNUR bir hatadir — sessizce
    bakilmayan bir sembolden iyidir.
    """
    limit = config.universe.max_symbols_streamed
    contexts = _contexts(limit + 20)
    ilgi = {f"DOLGU{i:03d}" for i in range(limit + 5)}

    secilen = scanner.scan(contexts, strategy_interest=ilgi)

    assert len(secilen) > limit
    assert {c.ticker for c in secilen} >= ilgi


def test_acik_pozisyon_ve_ilgi_BIRLIKTE_korunur(scanner, config):
    """Iki sabitleme sebebi birbirini ezmemeli."""
    contexts = _contexts(config.universe.max_symbols_streamed + 20)
    contexts["TUTULAN"] = _ctx("TUTULAN", rel_volume=0.1, adx=1.0)

    secilen = {
        c.ticker for c in scanner.scan(
            contexts, open_positions={"TUTULAN"}, strategy_interest={"ROST"},
        )
    }

    assert "TUTULAN" in secilen, "acik pozisyon dustu"
    assert "ROST" in secilen, "strateji ilgisi dustu"


# ── Likidite filtresi: config'te VARDI, HIC UYGULANMIYORDU ──────────
#
# YAKALANAN ACIK (2026-09-14): `price_min_usd`, `price_max_usd` ve
# `min_daily_volume_usd` config'te tanimliydi ve kodda HIC
# okunmuyordu. Evren 195 sembolken fark edilmezdi — liste elle
# secilmis buyuk kapitalizasyonlardan olusuyordu ve filtre gereksiz
# gorunuyordu.
#
# Evren 740'a cikinca olculdu: 272 sembol (%37) kendi config
# esiklerimizi ihlal ediyordu.
#     LESL 0.51 $     (esik 10 $)
#     BARK gunluk 384.312 $  (esik 20 M$, 52 kat alti)
#
# Boyle bir hissede spread devasadir; Bolum 3.3'un "spread asil
# dusman" kurali tam olarak bunu engellemek icin yazilmisti.


def _ctx_likidite(ticker: str, fiyat: float, dolar_hacim: float | None):  # noqa: ANN202
    import pandas as pd

    from src.config.schema import Regime
    from src.core.types import MarketContext

    row = pd.Series({
        "rel_volume": 2.0, "adx": 30.0, "atr_pct": 0.01, "ret_5": 0.0,
        "atr_14": 2.0, "dollar_volume_20": dolar_hacim,
    })
    return MarketContext(
        ticker=ticker, ts=pd.Timestamp("2026-09-14", tz="UTC").to_pydatetime(),
        decision=row, regime=Regime.TREND, reference_price=fiyat, extras={},
    )


def test_kurus_hissesi_ELENIR(scanner):
    """OLCULEN gercek deger: LESL 0.51 $."""
    secilen = {c.ticker for c in scanner.scan({
        "LESL": _ctx_likidite("LESL", 0.51, 896_853),
        "AAPL": _ctx_likidite("AAPL", 240.0, 12_336_620_682),
    })}
    assert "LESL" not in secilen, "kurus hissesi aday listesine girdi"
    assert "AAPL" in secilen


def test_likiditesiz_sembol_ELENIR(scanner):
    """OLCULEN gercek deger: BARK gunluk 384.312 $ (esigin 52 kat alti)."""
    secilen = {c.ticker for c in scanner.scan({
        "BARK": _ctx_likidite("BARK", 1.20, 384_312),
        "AAPL": _ctx_likidite("AAPL", 240.0, 12_336_620_682),
    })}
    assert "BARK" not in secilen


def test_ACIK_POZISYON_filtreye_takilmaz(scanner):
    """Tuttugumuz sembol elense pozisyon KOR yonetilirdi.

    Bir hisse aldiktan sonra likiditesi duserse onu izlemeyi
    birakmak, cikisi imkansizlastirir — tam ters yonde bir risk.
    """
    secilen = {c.ticker for c in scanner.scan(
        {"BARK": _ctx_likidite("BARK", 1.20, 384_312)},
        open_positions={"BARK"},
    )}
    assert "BARK" in secilen, "acik pozisyon likidite filtresine takildi"


def test_hacim_verisi_YOKSA_gecer(scanner):
    """'Olcemedim' ile 'olctum, dusuk' ayni sey degildir.

    Eksik veriye dayanarak elemek, soguk onbellekte tum evreni
    susturur — bu projenin en pahali ariza turu.
    """
    secilen = {c.ticker for c in scanner.scan({
        "YENI": _ctx_likidite("YENI", 50.0, None),
    })}
    assert "YENI" in secilen
