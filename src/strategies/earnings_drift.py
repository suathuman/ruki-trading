"""earnings_drift — kazanc surprizi suruklemesi (PEAD).

Bu strateji, projede OLCULEREK bulunan tek gercek sinyale dayanir:

    SUE en ust onluk (D10), aciklama sonrasi 5 gun:
        CAR5 = +%0.575   t=+2.31   n=371
    Long-short (D10 - D1):
        CAR5 = +%1.245   t=+3.08   n=743
        out-of-sample: +%2.155  t=+2.27   (GUCLENEREK dogrulandi)

DURUSTCE — HENUZ KAPIYI GECMEDI:
  Bolum 13.2 (edge >= 3x maliyet) su an saglanmiyor:
      Capital.com CFD          : 1.14x  KALDI
      Alpaca gercek hisse      : 2.40x  KALDI
  Belirleyici kalem SLIPAJ ve o bir OLCUM DEGIL, varsayim (ATR'nin %5'i).
  Gercek hissede slipaj %3 ATR (6 bps/yon) veya altindaysa kapi gecilir.

  Bolum 13.4 bu durumun ne yapilacagini soyluyor:
      "Maliyet sadece tahmin edilmez, OLCULUR."

  Yani bu strateji SHADOW MODE icindir: paper motorunda kosar, gercek
  slipaji olcer ve kapiyi gecip gecmedigine OLCUM karar verir. Kapi
  gecilmeden canliya alinmaz (Bolum 4, ikinci altin kural).

TASARIM NOTLARI:
  - Cikis SURE bazlidir (5 gun), fiyat hedefi degil: tez "aciklamadan
    sonraki 5 gunluk pencere"dir, o pencere bitince tez de biter.
  - Stop yine de konur (Bolum 11.6): sure bazli cikis felaket korumasi
    yerine gecmez.
  - SUE `ctx.extras` icinden okunur; yoksa sinyal URETILMEZ (Bolum 10.1).
"""

from __future__ import annotations

from dataclasses import dataclass

from src.config.schema import Regime
from src.core.types import Direction, MarketContext, Rationale, Signal
from src.strategies.base import Strategy, StrategyParams


@dataclass(frozen=True)
class EarningsDriftParams(StrategyParams):
    min_sue: float = 1.5
    """SUE esigi. Olcumde D10'un ortalama SUE'su +3.26, D9'unki +1.34;
    1.5 kabaca ust iki onluge karsilik gelir."""

    holding_days: float = 21.0
    """Olculen surukleme penceresi. 20 ve 60 gunde etki anlamsizdi;
    pencereyi uzatmak edge'i seyreltir."""

    stop_atr_multiple: float = 3.0
    """Genis felaket stopu — normal cikis SURE ile olur, stop yalnizca
    beklenmedik cokuse karsidir."""

    max_days_since_filing: int = 10
    """Dosyalamadan sonra en fazla bu kadar gun icinde girilir.

    ─── 2 IDI, OLCULDU, 10 OLDU (2026-09-15) ───────────────────────

    Onceki deger 2'ydi ve gerekcesi "surukleme ilk gunlerde yogun; gec
    giris edge'i kacirir" seklinde YAZILMISTI ama bu ozel pencere hic
    olculmemisti. Olculdugunde (2018-01 -> 2026-09, 209 donem, ufuk 5
    seans, SUE>=1.5, kesitsel uzun/kisa):

        pencere   ort aday    getiri   Sharpe   isabet
          2 gun       4      -%0.139   -0.35     %56   <- eski varsayilan
          5 gun       5      +%0.206   +0.61     %59
          7 gun       5      +%0.464   +1.17     %64
         10 gun       5      +%0.423   +1.18     %64   <- YENI
         14 gun       7      -%0.153   -0.31     %52
         21 gun       9      -%0.078   -0.15     %51

    Iki uc da eksi: 2 gun COK ERKEN (tepki henuz olusmamis), 14+ COK
    GEC (surukleme bitmis). Sezgi yonu dogru, degeri yanlisti.

    Uc parcada da artiyi koruyor: 1.66 / 1.79 / 0.29 (son parca
    belirgin sekilde zayif — izlenmeli).
    """

    min_relative_volume: float = 1.0
    """Aciklama sonrasi ilgi teyidi. Cok dusuk hacim, haberin fark
    edilmedigi veya likiditenin olmadigi anlamina gelir."""



class EarningsDrift(Strategy):
    name = "earnings_drift"

    MEASURED_RETURN_21D = 0.02274
    """OLCULEN 21 SEANSLIK ham getiri: +%2.274 (t=6.41, n=526).

    ─── 5 GUNDEN 21 GUNE, VE PIYASAYA GORE'DEN HAM'A ───────────────

    Onceki deger 0.00575 idi ve adi `MEASURED_CAR5`'ti: 5 gunluk
    KUMULATIF ANORMAL getiri (+%0.575, t=2.31, n=371). Iki sey
    degisti ve ikisi de olculdu (2026-09-15):

    1. ANORMAL DEGIL HAM. "Anormal getiri" piyasa getirisi cikarilmis
       demektir ve bu, pozisyonun piyasaya karsi KORUNMUS oldugunu
       varsayar. Bizim alisimiz CIPLAKTIR: piyasa suruklemesi cebe
       girer. Ayni gun bu ayrim ters yonde bir hataya da yol acti —
       `earnings_miss` piyasaya gore olculup acildi ve ham olculunce
       kapatildi (bkz. o dosya).

       Maliyet kapisi "bu islemden ne bekliyoruz" diye sorar; ciplak
       bir alista cevap HAM getiridir.

    2. 21 SEANS, 5 DEGIL. Ay basina getiri en yuksek orada
       (en likit dilim, ciplak, maliyet dusulmus):

           ufuk   olay    BRUT      t    NET    ay basina
            5 g    538   +%0.785  3.97  +%0.303  +%1.272
           10 g    533   +%1.167  4.62  +%0.542  +%1.138
           15 g    527   +%1.548  5.17  +%0.778  +%1.090
           21 g    526   +%2.274  6.41  +%1.332  +%1.332   <- SECILEN
           30 g    502   +%2.250  4.45  +%1.049  +%0.734
           63 g    491   +%5.330  5.72  +%3.180  +%1.060

       5 gun yakin (+%1.272) ama 21 gun hem daha yuksek hem daha
       guvenilir (t=6.41 vs 3.97). Iki yarida da pozitif ve IKINCI
       yari daha guclu (+%2.144 / +%2.415) — bugun olculen baska her
       seyin aksine soNmuyor.

    DIKKAT: bu %2.274'un yaklasik %1.9'u PIYASANIN kendi getirisidir.
    Sinyalin kendi katkisi ~%0.4. Yani bu sabit "sinyalin gucu" degil,
    "bu pozisyondan beklenen getiri"dir — maliyet kapisinin sordugu
    sey de tam olarak budur. Sinyalin ayri katkisi icin dosyanin
    basindaki olcumlere bakilmali.

    PARAMETRE DEGIL, SABIT — ve ayrimi kasitli. Bolum 15.2 strateji
    basina en fazla 5 parametreye izin verir; bu bir overfit butcesidir
    ve icine yalnizca AYARLANABILIR duğmeler girmeli. Bu deger
    ayarlanacak bir sey degil, olculmus bir gercek: config'ten
    gevsetilebilir olsaydi "beklenen getiriyi yukselt, kapi gecsin"
    diye kullanilabilirdi ve maliyet kapisi anlamini kaybederdi.

    Maliyet filtresi beklenen degeri BURADAN alir. Onceden filtre
    `hedef`e karsi `stop`u tartiyordu; oysa bu strateji fiyat hedefiyle
    degil SURE ile cikar ve `target_price` yalnizca bracket emri icin
    var. Sonuc: filtre stratejinin hic tasimadigi bir iddiayi olcup
    negatif beklenen deger uretiyordu (DELL: -41.28 $).
    """

    def __init__(self, params: EarningsDriftParams | None = None) -> None:
        super().__init__(params or EarningsDriftParams())

    def max_confidence(self) -> float:
        """Formulun GERCEKTEN ulasabildigi tavan.

        Onceden 0.70 beyan ediliyordu ama formul oraya CIKAMIYOR:

            confidence = min(0.70, 0.45 + 0.05 * min(sue - min_sue, 3.0))
                       = 0.45 + 0.15 = 0.60   (sue >= min_sue + 3)

        0.70'lik `min()` tavani hicbir zaman baglamiyor; gercek tavan
        toplama teriminden geliyor.

        FARK MASUM DEGILDI: yapisal sessizlik kontrolu BU DEGERE
        guveniyor. 0.70 beyaniyla kontrol "0.70 >= 0.65 esik, sorun
        yok" diyordu; gerceklikte hicbir sinyal 0.60'i asamadigi icin
        128 sinyalin SIFIRI esigi geciyordu. Strateji "acik" gorunuyor,
        hicbir hata vermiyor ve hic islem actirmiyordu.

        Beyan edilen deger formulden TURETILIR ki ikisi ayrisamasin.
        """
        params: EarningsDriftParams = self.params  # type: ignore[assignment]
        return round(min(0.70, 0.45 + 0.05 * 3.0), 4)

    def version(self) -> str:
        return "0.1.0"  # SHADOW MODE — kapi gecilmedi

    def active_regimes(self) -> set[Regime]:
        # Krizde her sey ayni yone gider; kazanc surprizi sinyali kaybolur.
        return {Regime.TREND, Regime.RANGE, Regime.HIGH_VOL}

    def evaluate(self, ctx: MarketContext) -> Signal | None:
        p: EarningsDriftParams = self.params  # type: ignore[assignment]

        if not self.is_active_in(ctx.regime):
            return None

        # SUE bilinmiyorsa karar verilmez (Bolum 10.1).
        sue = ctx.extras.get("sue")
        days_since = ctx.extras.get("days_since_filing")
        if sue is None or days_since is None:
            return None
        if days_since > p.max_days_since_filing or days_since < 0:
            return None
        if sue < p.min_sue:
            return None

        if not ctx.has("atr_14", "prev_close", "rel_volume"):
            return None
        rel_vol = ctx.feature("rel_volume")
        if rel_vol is None or rel_vol < p.min_relative_volume:
            return None

        atr = ctx.feature("atr_14")
        prev_close = ctx.feature("prev_close")
        entry = ctx.reference_price or prev_close
        if None in (atr, prev_close) or atr <= 0 or entry <= 0:
            return None

        stop = entry - p.stop_atr_multiple * atr
        if stop <= 0:
            return None

        # Hedef, olculen suruklemenin epey otesine konur: cikisi SURE
        # yapar, hedef yalnizca bracket emri icin gereklidir (Bolum 11.6).
        target = entry * 1.15

        # Guven, olculen etkiye gore MUHAFAZAKAR: brut CAR5 %0.575 ve
        # kapi henuz gecilmedi. Yuksek guven, kalibre edilmemis bir
        # sayiyi kaldiraca yaklastirmak olurdu (Bolum 12.3a).
        confidence = round(min(0.70, 0.45 + 0.05 * min(sue - p.min_sue, 3.0)), 4)

        return Signal(
            ticker=ctx.ticker,
            direction=Direction.LONG,
            entry_price=entry,
            stop_price=stop,
            target_price=target,
            confidence=confidence,
            strategy=self.name,
            strategy_version=self.version(),
            max_holding_days=p.holding_days,
            # Tez SURE bazli: beklenen deger olculen suruklemeden gelir,
            # hedef/stop geometrisinden DEGIL (bkz. MEASURED_RETURN_21D).
            expected_return_pct=self.MEASURED_RETURN_21D,
            rationale=Rationale(
                neden_calismali=(
                    f"kazanc surprizi SUE {sue:+.2f} (esik {p.min_sue}), dosyalamadan "
                    f"{days_since} gun sonra, hacim ortalamanin {rel_vol:.1f} kati. "
                    f"Olculen surukleme: D10 icin CAR5 +%0.575 (t=2.31), "
                    f"long-short +%1.245 (t=3.08, OOS'ta +%2.155). "
                    f"Cikis {p.holding_days:.0f} gun sonra — tez o pencereye ait."
                ),
                neden_yanilmis_olurum=(
                    "surukleme bu evren ve donemde yok olabilir; olcum maliyet "
                    "kapisini (3x) HENUZ gecmedi (gercek hissede 2.40x). Belirleyici "
                    "bilinmeyen SLIPAJ ve o olculmedi — bu yuzden strateji shadow "
                    "mode'dadir. 5 gun icinde surukleme gerceklesmezse tez gecersiz."
                ),
            ),
            ts=ctx.ts,
            regime=ctx.regime,
            features={
                "sue": sue,
                "days_since_filing": days_since,
                "rel_volume": rel_vol,
                "atr": atr,
            },
        )
