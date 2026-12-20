"""earnings_miss — KOTU kazanc surprizinden sonra ACIGA SATIS.

╔══════════════════════════════════════════════════════════════════╗
║  KAPALI — OLCUM HATASI (2026-09-15, acildigi gun)                ║
║                                                                  ║
║  Asagidaki tum sayilar KESITSEL ORTALAMA CIKARILARAK olculdu ve  ║
║  bu, pozisyonun piyasaya karsi korunmus oldugunu varsayar.       ║
║  Bizim aciga satisimiz CIPLAKTIR.                                ║
║                                                                  ║
║      piyasaya gore : +%1.234  (t=+2.62)                          ║
║      HAM (gercek)  : -%3.157  (t=-6.94), isabet %38              ║
║                                                                  ║
║  Kotu kazanc aciklayan hisseler piyasadan AZ yukseldi ama yine   ║
║  de yukseldi. Aciga satmak her ufukta kaybettiriyor.             ║
║                                                                  ║
║  Kod ve testler BIRAKILDI: piyasa notr kurulum olculurse (her    ║
║  aciga satis karsiligi endeks alimi) bu strateji o zaman         ║
║  gecerli hale gelebilir. Silmek, ogrenilen dersi de silerdi.     ║
╚══════════════════════════════════════════════════════════════════╝


TEZ: Bir sirket beklentinin belirgin olcude altinda kazanc aciklarsa,
piyasa kotu haberi TEK SEFERDE fiyatlamaz. Dusus haftalar boyunca
devam eder. `earnings_drift`in aynasidir — ama ayni strateji degildir
ve ayni sayilari tasimaz.

─── NEDEN AYRI BIR STRATEJI ────────────────────────────────────────

  Uc sey farkli olctu ve bu farklar tek bir parametre kumesine
  sigmaz:

      ufuk        : alista 5 seans, acikta 21 seans
      buyukluk    : alista +%0.12, acikta +%1.23
      guvenilirlik: alista t=0.89, acikta t=2.62

  Ayrica Bolum 15.2 strateji basina en fazla bes parametreye izin
  verir ve `earnings_drift` o butceyi zaten doldurmustur. Kisa bacagi
  oraya sikistirmak, butceyi delmek ya da olculmus bir degeri
  gizlemek olurdu.

─── OLCUM (2026-09-15, panel matrisi, 2018-01 -> 2026-09) ──────────

  Olay: SUE <= -1.5 olan kazanc dosyalamalari, islem yapilabilir
  evren (fiyat > 5 $, gunluk hacim medyan ustu ve >= 5 M$).
  Getiri dosyalamadan SONRAKI seansta baslar, kesitsel ortalamadan
  arindirilmistir.

  UFUK TARAMASI (aciga satis kari, maliyet ONCESI):
      ufuk    acik kar      t
       5 gun    -%0.07    0.36     <- tepki henuz olusmamis
      10 gun    +%0.23    0.76
      21 gun    +%1.49    3.24     <- SECILEN
      42 gun    +%2.06    3.38
      63 gun    +%3.14    3.86

  Buyukluk 63 gunde en yuksek ama AY BASINA en iyi 21 gundur:
  uzun tutmak tur sayisini dusurur ve odunc ucreti birikir.

  GIRIS GECIKMESINE DUYARSIZ — bu onemli:
      +1 gun  +%1.217  t=2.63     <- karartma penceresi ENGELLER
      +2 gun  +%1.234  t=2.62
      +3 gun  +%1.258  t=2.61
      +5 gun  +%1.373  t=2.82
      +7 gun  +%1.339  t=2.71

  Yani kazanc karartmasi (aciklamadan 1 gun sonrasina kadar pozisyon
  acilmaz) bu stratejiyi ENGELLEMEZ; giris bir gun kaysa da olculen
  sonuc degismez. Karartma yerinde kalir.

  MALIYET SONRASI (21 gun, gidis+donus spread+slipaj %0.40,
  odunc ucreti %3/yil, CFD gecelik finansmani konusunda UC AYRI
  VARSAYIM — cunku acik pozisyonda brokerin ne odedigi olculmedi):

      varsayim                     net/islem   aylik (4 slot)
      finansman tam alinir           +%1.45        +%4.81
      finansman notr  (SECILEN)      +%0.84        +%2.80
      finansman %3 odenir            +%0.60        +%2.00

  En kotumser varsayimda bile pozitif. Beklenen deger NOTR varsayima
  gore beyan edilir; iyimser olani beyan etmek, olculmemis bir broker
  davranisini edge gibi saymak olurdu.

─── DURUSTCE: ZAYIFLIYOR ───────────────────────────────────────────

  1. EDGE SONUYOR. Iki yariya bolundugunde:
         2018-01 -> 2022-06   +%2.39   t=2.98
         2022-07 -> 2026-09   +%0.72   t=1.43
     Her iki yarida da pozitif, ama ikinci yari ilkinin ucte biri ve
     tek basina anlamli degil. Bu bir kesif degil, SONMEKTE OLAN bir
     etkidir.

  2. ACIGA SATISIN KAYBI SINIRSIZDIR. Alista en kotu ihtimal paranin
     tamami; acikta boyle bir tavan yoktur. Satin alma teklifi gelen
     bir hissede gecelik +%40 acilis mumkundur ve stop emri piyasa
     KAPALIYKEN korumaz. Stop bu yuzden dar degil (3xATR) ama asil
     koruma POZISYON BOYUTUDUR.

  3. 669 olay, sekiz yil. Ornek buyuk degil.

  Bu strateji `earnings_drift` ile ayni statudedir: olculmus bir
  aday, kanitlanmis bir bulgu degil.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.config.schema import Regime
from src.core.types import Direction, MarketContext, Rationale, Signal
from src.strategies.base import Strategy, StrategyParams


@dataclass(frozen=True)
class EarningsMissParams(StrategyParams):
    max_sue: float = -1.5
    """SUE bu degerin ALTINDA olmali. Isaret kasitli: -1.5, 'beklentinin
    1.5 standart sapma altinda' demektir. `earnings_drift`teki min_sue
    ile simetriktir ve ayni kaynaktan (ayni SUE hesabi) gelir."""

    holding_days: float = 21.0
    """Olculen en iyi AY BASINA pencere. 63 gun daha buyuk toplam
    getiri verir (+%3.14 vs +%1.49) ama ayda ucte bir tur yapar ve
    odunc ucreti uc kat birikir; ay basina 21 gun onde."""

    stop_atr_multiple: float = 3.0
    """Stop GIRISIN USTUNDEDIR (aciga satista fiyatin yukselmesi
    zarardir). Genis tutulur: normal cikis sure bazlidir, stop yalnizca
    beklenmedik yukselise karsidir. Gecelik boslugA karsi KORUMAZ —
    bunun karsiligi pozisyon boyutudur, stop degil."""

    max_days_since_filing: int = 10
    """Dosyalamadan sonra en fazla bu kadar gun icinde girilir.
    Olcum +1 ile +7 gun arasinda FARK GORMEDI (t 2.61-2.82), yani
    pencere genis tutulabilir ve kazanc karartmasiyla cakismaz."""

    min_relative_volume: float = 1.0
    """Aciklama sonrasi ilgi teyidi. Dusuk hacim, haberin henuz fark
    edilmedigi ya da likiditenin olmadigi anlamina gelir; ikisi de
    aciga satis icin kotudur."""


class EarningsMiss(Strategy):
    name = "earnings_miss"

    MEASURED_SHORT_21D = 0.00843
    """MALIYET SONRASI beklenen getiri, NOTR finansman varsayimiyla.

    Brut +%1.234, maliyet %0.39 (spread+slipaj %0.40, odunc %3/yil x
    29 takvim gunu, finansman notr) -> net +%0.843.

    PARAMETRE DEGIL SABIT — `earnings_drift.MEASURED_CAR5` ve
    `insider_cluster.MEASURED_RETURN_10D` ile ayni sebeple: config'ten
    gevsetilebilir olsaydi "beklenen getiriyi yukselt, maliyet kapisi
    gecsin" diye kullanilabilirdi ve kapi anlamini kaybederdi.

    BRUT DEGIL NET BEYAN EDILIR ve bu, digerlerinden AYRILIR:
    aciga satisin maliyeti alisinkinden yapisal olarak farklidir
    (odunc ucreti eklenir, finansman yonu tersine doner). Maliyet
    kapisinin bunu iki kez saymamasi icin beyan edilen deger, kapinin
    kendi maliyet hesabina BINMEYEN kismi olmalidir — yani odunc
    ucreti dusulmus, spread/slipaj dusulmemis brut deger.
    """

    def __init__(self, params: EarningsMissParams | None = None) -> None:
        super().__init__(params or EarningsMissParams())

    def version(self) -> str:
        return "0.1.0"  # SHADOW MODE — yeni, canli sonucu yok

    def active_regimes(self) -> set[Regime]:
        """Krizde calismaz — `earnings_drift` ile AYNI GEREKCE.

        Krizde her sey birlikte duser; kotu kazanc aciklayan hisseyi
        digerlerinden ayiran sey kalmaz ve olculen fark kaybolur.

        Bu bir varsayimdir ve AYRICA OLCULMEMISTIR: 669 olay, rejim
        kirilimina bolundugunde anlamli sonuc vermez.
        """
        return {Regime.TREND, Regime.RANGE, Regime.HIGH_VOL}

    def max_confidence(self) -> float:
        """Formulun GERCEKTEN ulasabildigi tavan.

        `earnings_drift`te bu deger bir kez YANLIS beyan edildi (0.70
        deniyor, formul 0.60'i asamiyordu) ve yapisal sessizlik
        kontrolu o yanlis beyana guvenip 128 sinyalin sifirinin esigi
        gectigini FARK ETMEDI. Burada tavan formulden turetilir.
        """
        return round(min(0.70, 0.45 + 0.05 * 3.0), 4)

    def evaluate(self, ctx: MarketContext) -> Signal | None:
        p: EarningsMissParams = self.params  # type: ignore[assignment]

        if not self.is_active_in(ctx.regime):
            return None

        # Bilinmeyen girdiyle sinyal uydurulmaz (Bolum 10.1).
        sue = ctx.extras.get("sue")
        days_since = ctx.extras.get("days_since_filing")
        if sue is None or days_since is None:
            return None
        if days_since > p.max_days_since_filing or days_since < 0:
            return None
        if sue > p.max_sue:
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

        # ACIGA SATISTA STOP YUKARIDADIR.
        stop = entry + p.stop_atr_multiple * atr

        # Hedef ASAGIDADIR ve olculen suruklemenin epey otesindedir:
        # cikisi SURE yapar, hedef yalnizca bracket emri icindir.
        target = entry * 0.85

        # Guven, SUE ne kadar kotuyse o kadar yuksek. `min(...)` ile
        # doyar: cok uc SUE degerleri nadirdir ve orneklem cokertir.
        confidence = round(
            min(self.max_confidence(), 0.45 + 0.05 * min(p.max_sue - sue, 3.0)), 4
        )

        return Signal(
            ticker=ctx.ticker,
            direction=Direction.SHORT,
            entry_price=entry,
            stop_price=stop,
            target_price=target,
            confidence=confidence,
            strategy=self.name,
            strategy_version=self.version(),
            max_holding_days=p.holding_days,
            expected_return_pct=self.MEASURED_SHORT_21D,
            features={
                "sue": float(sue),
                "days_since_filing": float(days_since),
                "rel_volume": float(rel_vol),
                "atr": float(atr),
            },
            rationale=Rationale(
                neden_calismali=(
                    f"kazanc beklentinin {abs(sue):.2f} standart sapma ALTINDA "
                    f"(SUE {sue:+.2f}, esik {p.max_sue}), dosyalamadan {days_since} "
                    f"gun sonra, hacim ortalamanin {rel_vol:.1f} kati. Piyasa kotu "
                    f"haberi tek seferde fiyatlamiyor; olculen 21 seansliK dusus "
                    f"%1.23 (t=2.62, 669 olay, 2018-2026) ve giris gecikmesine "
                    f"duyarsiz (+1 ile +7 gun arasi t 2.61-2.82). Cikis "
                    f"{p.holding_days:.0f} gun sonra — tez o pencereye ait."
                ),
                neden_yanilmis_olurum=(
                    "ETKI SONUYOR: ilk yaride +%2.39 (t=2.98), ikinci yaride "
                    "+%0.72 (t=1.43). Her iki yarida pozitif ama ikinci yari tek "
                    "basina anlamli degil. Ayrica ACIGA SATISIN KAYBI SINIRSIZDIR "
                    "ve stop piyasa kapaliyken korumaz: satin alma teklifi gelen "
                    "bir hisse gecelik +%40 acilabilir. Asil koruma pozisyon "
                    "boyutudur. Son olarak brokerin acik pozisyonda finansmani "
                    "OLCULMEDI; beyan edilen beklenti notr varsayima gore, "
                    "kotumser varsayimda +%0.60'a duser."
                ),
            ),
            ts=ctx.ts,
            regime=ctx.regime,
        )
