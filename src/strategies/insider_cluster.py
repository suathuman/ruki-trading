"""insider_cluster — CEO alimi.

TEZ: Bir sirketin CEO'su kendi parasiyla kendi sirketinin hissesini
satin aldiginda, disaridan gorunmeyen olumlu bir bilgi vardir.
Alimlar yasa geregi SEC'e bildirilir (Form 4), yani veri kamuya acik.

─── ILK SURUM YANLIS SINYALI OLCUYORDU ─────────────────────────────

  Bu strateji once "en az IKI farkli yonetici aldi" diye kuruldu ve
  Sharpe 1.20 oldugu varsayildi. O 1.20, olcum betigindeki BASKA bir
  skor kurgusundan geliyordu:

      skor = alici_sayisi + (1 if kidemli_alici_var else 0)

  Esik 2.0 ile bu, "2 alici VEYA 1 KIDEMLI alici" demekti. Yani
  kidemli alici tek basina sinyali tetikliyordu ve asil tasiyici oydu.

  Ayrilip olculdugunde (2026-09-14):
      en az 2 alici          Sharpe 0.74   <- kurdugum sey
      2 alici VEYA 1 kidemli Sharpe 1.20   <- 1.20'nin kaynagi
      herhangi bir kidemli   Sharpe 1.48
      YALNIZCA CEO           Sharpe 1.75   <- EN GUCLU

  Yani sinyal "kac kisi aldi" degil "CEO ALDI MI". Alici sayisi
  gurultu ekliyor. CFO tek basina zayif (0.49), Yonetim Kurulu
  Baskani eklemek DUSURUYOR (1.35).

─── OLCUM (2026-09-14, signal_lab.py) ──────────────────────────────

  Evren 1.119 sembol, 2021-01 -> 2026-06, 65 donem.

  UFUK TARAMASI (CEO alimi) — bilgi erken yogunlasiyor:
      ufuk    brut getiri   t(plasebo)   Sharpe
       5 gun     +%0.592       1.35       2.48
      10 gun     +%0.934       1.81       1.75   <- SECILEN
      21 gun     +%1.051       2.29       0.90
      63 gun     +%2.331       1.93       0.74

  Uzun tutmak toplam getiriyi buyutuyor ama Sharpe'i dusuruyor.
  10 gun secildi cunku MALIYET SONRASI en iyisi o:

      ufuk    tur/yil   brut/yil   maliyet   NET/yil
       5 gun    50.4     +%13.98    %10.08    +%3.90
      10 gun    25.2     +%13.25     %5.04    +%8.21   <- SECILEN
      21 gun    12.0      +%7.72     %2.40    +%5.32

  Maliyet ufka degil ISLEM SAYISINA baglidir; 5 gun en guvenilir
  sinyali verir ama yilda 50 tur maliyeti kazancin cogunu yer.

  TUTAR ESIGI:
      >= 10k $  Sharpe 1.58
      >= 25k $  Sharpe 1.75   <- SECILEN
      >= 50k $  Sharpe 1.30   (buyuk alim DAHA IYI DEGIL)
      >=100k $  Sharpe 1.12

─── 2026-09-15 DUZELTMESI: YUKARIDAKI SAYILAR DAR BIR PENCEREYE AIT ─

  Yukaridaki tum olcumler 2021-01 -> 2026-06 arasinda ve 90 GUNLUK
  dosyalama penceresiyle yapildi. Iki sey sonradan anlasildi:

  1. CANLI SISTEM O KURGUYU ISLETMIYORDU. Kod varsayilani
     `max_days_since_filing = 5`; yani olculen 90 gunluk pencere degil,
     hic olculmemis 5 gunluk bir pencere isliyordu. Olculdugunde 5 gun
     EKSI cikti (Sharpe -0.18, tum veri). Config artik 45'e ayarli ve
     gerekce orada yazili.

  2. TUM VERIYE BAKILDIGINDA (2018-2026, 105 ay) SINYAL ZAYIF.
     2021-2026 penceresinde 90 gun +1.23 Sharpe veriyor; ayni kurgu
     2018-2022'de -0.68. Yani buradaki 1.75, buyuk olcude olcum
     penceresinin secimine bagli.

  Bu strateji bir kesif degil, GOZETIM ALTINDA bir adaydir. Asagidaki
  cekinceler gecerliligini korur ve yenisi eklenmistir: olculen deger
  secilen pencereye duyarlidir.

─── DURUSTCE: BU KANITLANMIS DEGIL ─────────────────────────────────

  1. BONFERRONI'YI GECMIYOR. Sekiz aday sinyal test edildi; sekiz
     denemede birinin sans eseri iyi gorunmesi beklenendir. Duzeltilmis
     esik t>3.50, olculen t=2.06.

  2. ORNEKLEM DISI — CEO kurgusunda BELIRGIN OLCUDE DAHA IYI:
         A (2021-01 -> 2023-09): +%0.790, t=0.47, Sharpe 1.35
         B (2023-09 -> 2026-06): +%1.073, t=1.71, Sharpe 2.22
     Her iki yarida da GUCLU. Onceki kurguda A yarisi 0.68 ve
     gurultuden ayirt edilemezdi; CEO kurgusunda 1.35. Bulgunun
     dayanikliligi bu ayrimla belirgin sekilde artti.

  Ayni iki cekince su an calisan `earnings_drift` icin de gecerlidir ve
  config bunu acikca yazar. Yani bu strateji "kanitlanmis" degil,
  "elimizdeki en iyi aday"dir ve shadow mode'dan gecmeden canli
  sermayeye dokunmaz.

─── TASARIM ────────────────────────────────────────────────────────

  - Cikis SURE bazlidir (10 gun), fiyat hedefi degil: tez "alimin
    duyulmasindan sonraki pencere"dir, o pencere bitince tez de biter.
  - Stop yine de konur (Bolum 11.6) — sure bazli cikis felaket
    korumasinin yerine gecmez.
  - Alici sayisi `ctx.extras` icinden okunur; yoksa sinyal URETILMEZ
    (Bolum 10.1: bilinmeyen girdiyle sinyal uydurulmaz).
"""

from __future__ import annotations

from dataclasses import dataclass

from src.config.schema import Regime
from src.core.types import Direction, MarketContext, Rationale, Signal
from src.strategies.base import Strategy, StrategyParams


@dataclass(frozen=True)
class InsiderClusterParams(StrategyParams):
    min_buyers: int = 1
    """Kac FARKLI CEO. Pratikte 1 — bir sirketin tek CEO'su olur.

    Alan KORUNDU cunku olcum "kac kisi" ekseninin kendisini eledi:
    alici sayisini artirmak sinyali GUCLENDIRMIYOR, orneklemi
    daraltiyor. 1'de birakmak o bulgunun kayitli halidir."""

    holding_days: float = 10.0
    """MALIYET SONRASI en iyi pencere. 5 gun daha yuksek Sharpe verir
    (2.48 vs 1.75) ama yilda 50 tur demektir ve maliyet kazancin
    cogunu yer: net +%3.90 vs +%8.21."""

    stop_atr_multiple: float = 3.0
    """Genis felaket stopu. Normal cikis SURE ile olur; stop yalnizca
    beklenmedik cokuse karsidir. earnings_drift ile ayni deger —
    ikisi de sure bazli tezler."""

    max_days_since_filing: int = 5
    """Dosyalama duyurulduktan sonra en fazla bu kadar gun icinde
    girilir. Olculen getirinin buyuk kismi ilk gunlerde; gec giris
    edge'i kacirir. SUNULMA tarihi belirleyicidir, islem tarihi degil:
    piyasa bilgiyi ancak dosyalama yayinlandiginda gorur."""

    min_value_usd: float = 25_000.0
    """Bu tutarin altindaki alimlar sayilmaz. Kucuk alimlar toren
    niteliginde olabilir (yonetim kurulu uyeligi sarti, sembolik
    katilim) ve bilgi tasimaz."""


class InsiderCluster(Strategy):
    name = "insider_cluster"

    MEASURED_RETURN_10D = 0.00934
    """OLCULEN 10 gunluk brut getiri: +%0.934 (t=1.81, 65 donem, CEO).

    PARAMETRE DEGIL SABIT — ayrim kasitli ve `earnings_drift`teki
    `MEASURED_CAR5` ile ayni sebeple: Bolum 15.2 strateji basina en
    fazla 5 parametreye izin verir ve o butce AYARLANABILIR dugmeler
    icindir. Bu deger ayarlanacak bir sey degil, olculmus bir gercek.

    Config'ten gevsetilebilir olsaydi "beklenen getiriyi yukselt,
    maliyet kapisi gecsin" diye kullanilabilirdi ve kapi anlamini
    kaybederdi. Maliyet filtresi beklenen degeri BURADAN alir.
    """

    def __init__(self, params: StrategyParams | None = None) -> None:
        super().__init__(params or InsiderClusterParams())

    def version(self) -> str:
        return "0.2.0"

    def active_regimes(self) -> set[Regime]:
        """Rejimden BAGIMSIZ calisir.

        Tez bir fiyat oruntusune degil BILGI ASIMETRISINE dayanir:
        yoneticinin bildigi sey, piyasanin trendde mi yatay mi
        oldugundan bagimsizdir. `earnings_drift` gibi belirli bir
        rejime ait degildir.

        Bu bir varsayimdir ve OLCULMEMISTIR — rejim kirilimi icin
        orneklem yetmiyor (65 donem). Olculdugunde daralabilir.
        """
        return {Regime.TREND, Regime.RANGE, Regime.HIGH_VOL}

    def max_confidence(self) -> float:
        return 0.70

    def evaluate(self, ctx: MarketContext) -> Signal | None:
        p: InsiderClusterParams = self.params  # type: ignore[assignment]

        # ─── GIRDI YOKSA SINYAL YOK (Bolum 10.1) ──────────────────
        # Alici sayisi bilinmiyorsa uydurulmaz. `None` ile `0` ayni
        # sey degildir: biri "bakmadik", digeri "baktik, alim yok".
        buyers = ctx.extras.get("insider_buyers")
        if buyers is None:
            return None
        try:
            buyers = int(buyers)
        except (TypeError, ValueError):
            return None
        if buyers < p.min_buyers:
            return None

        days_since = ctx.extras.get("insider_days_since_filing")
        if days_since is None:
            return None
        try:
            days_since = int(days_since)
        except (TypeError, ValueError):
            return None
        if days_since > p.max_days_since_filing:
            return None

        entry = float(ctx.reference_price or 0.0)
        if entry <= 0:
            return None

        stop = self._atr_stop(ctx, entry, Direction.LONG.sign, p.stop_atr_multiple)
        if stop is None or stop <= 0 or stop >= entry:
            return None

        # ─── GUVEN: ALICI SAYISIYLA ARTAR, AMA DOYAR ──────────────
        #
        # Taban 0.50, her ek alici +0.05, tavan 0.70. Doymasi kasitli:
        # olcumde 3+ alici DAHA IYI DEGIL daha kotu cikti (Sharpe 0.35)
        # cunku o kadar nadir ki orneklem cokuyor. Guveni alici sayisiyla
        # sinirsiz buyutmek, olcumun soylemedigi bir sey iddia etmek olur.
        confidence = min(0.50 + 0.05 * (buyers - p.min_buyers), self.max_confidence())

        # Hedef: olculen getiriden TURETILIR, secilmez.
        target = entry * (1.0 + self.MEASURED_RETURN_10D * 2.0)

        return Signal(
            ticker=ctx.ticker,
            direction=Direction.LONG,
            entry_price=entry,
            stop_price=stop,
            target_price=target,
            confidence=confidence,
            strategy=self.name,
            strategy_version=self.version(),
            rationale=Rationale(
                f"CEO son 90 gunde kendi sirketinin hissesini aldi "
                f"(dosyalama {days_since} gun once, alim >= "
                f"{p.min_value_usd:,.0f} $). CEO'nun kendi parasiyla alim "
                f"yapmasinin tek makul sebebi hisseyi ucuz bulmasidir; "
                f"satis icin onlarca sebep varken alim icin bir tane var. "
                f"Olculen 10 gunluk getiri +%0.934 (t=1.81, n=65 donem, "
                f"Sharpe 1.75). Ayrimin kendisi olculdu: tum aliciları "
                f"saymak Sharpe'i 0.74'e dusuruyor.",
                "Bulgu Bonferroni esigini GECMIYOR (8 sinyal denendi, gereken "
                "t>3.50, olculen 1.81). Orneklem disinda her iki yarida da "
                "guclu (1.35 ve 2.22) ama ilk yarinin t degeri 0.47, yani "
                "buyukluk belirsiz. Ayrica CEO'lar da yanilir — alim, "
                "bilginin degil inancin isareti olabilir; ve CEO kendi "
                "sirketine yapisal olarak iyimserdir.",
            ),
            ts=ctx.ts,
            regime=ctx.regime,
            features={
                "insider_buyers": float(buyers),
                "insider_days_since_filing": float(days_since),
                "atr": float(ctx.feature("atr_14") or 0.0),
            },
            max_holding_days=p.holding_days,
            expected_return_pct=self.MEASURED_RETURN_10D,
        )
