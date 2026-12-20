"""Pozisyon buyuklugu (Bolum 11.1).

    risk_tutari   = ozkaynak x risk_yuzdesi        # 2000 x 0.01 = 20 $
    stop_mesafesi = |giris - stop|                 # ATR bazli, 1.5-2 x ATR
    adet          = risk_tutari / stop_mesafesi

Sabit yuzde stop KULLANILMAZ: her hissenin volatilitesi farklidir.
100 $'lik sakin bir hissede %2 stop genis, volatil bir bicyoteknolojide
ayni %2 daracik ve gurultuye takilir.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from src.config.schema import RiskConfig
from src.core.types import Direction, Signal


def _floor_to_step(size: float, step: float) -> float:
    """Boyutu lot adimina ASAGI yuvarla (epsilon toleransli, temiz ondalik).

    int(size/step)*step iki sorun uretiyordu: int(0.3/0.1)=2 (bir adim
    eksik) ve 0.7000000000000001 gibi artefaktlar. Epsilon yalnizca
    float gurultusunu telafi eder (1e-9 adim); gercek yukari yuvarlama
    yapmaz, risk butcesi asilmaz.
    """
    n = math.floor(size / step + 1e-9)
    decimals = max(0, -int(math.floor(math.log10(step) + 1e-9))) + 2
    return round(n * step, decimals)


@dataclass(frozen=True)
class PositionSize:
    """Hesaplanan pozisyon boyutu ve arkasindaki aritmetik.

    IKI PARA BIRIMI VARDIR VE KARISTIRILMASI SESSIZ HATA URETIR:

      *_usd alanlari  : ENSTRUMAN para biriminde (AAPL icin USD).
          Emir gonderirken ve fiyat karsilastirirken bunlar kullanilir.

      *_account alanlari : HESAP para biriminde (bizim demo'da CHF).
          Risk limitleri hesap biriminde tanimlidir (ozkaynagin %X'i),
          bu yuzden risk motoru BUNLARI kullanmalidir.

    Ayni para biriminde calisiliyorsa ikisi esittir ve fark gorunmez —
    tam da bu yuzden hata sessizdir: kod tek para birimli bir hesapta
    dogru calisir, cok para birimli hesapta sessizce yanlis calisir.
    """

    size: float
    notional_usd: float
    risk_usd: float
    stop_distance: float
    margin_required_usd: float
    is_viable: bool
    reason: str = ""
    fx_rate: float = 1.0
    """Hesap -> enstruman kuru. 1.0 = ayni para birimi."""

    leverage_capped: bool = False
    """Boyut, kaldirac tavani yuzunden KUCULTULDU mu.

    Gorunur olmasi sart: kirpilmis bir islemde gerceklesen risk,
    hedeflenen `risk_per_trade_pct`ten DUSUKTUR. Bu bilgi kaybolursa
    islem defteri "%X riskle girdik" der ama girilmemistir, ve
    kalibrasyon yanlis girdiyle beslenir.
    """

    requested_size: float = 0.0
    """Kirpma oncesi istenen boyut. `leverage_capped` ise farki gosterir."""

    @property
    def notional_account(self) -> float:
        """Nominal, HESAP para biriminde."""
        return self.notional_usd / self.fx_rate if self.fx_rate else 0.0

    @property
    def risk_account(self) -> float:
        """Riske edilen tutar, HESAP para biriminde.

        Risk limitleri ("ozkaynagin %1'i") hesap biriminde tanimli
        oldugu icin risk motoru bunu kullanmali.
        """
        return self.risk_usd / self.fx_rate if self.fx_rate else 0.0

    @property
    def margin_required_account(self) -> float:
        """Gereken marj, HESAP para biriminde."""
        return self.margin_required_usd / self.fx_rate if self.fx_rate else 0.0

    def __str__(self) -> str:
        if not self.is_viable:
            return f"uygulanamaz: {self.reason}"
        text = (
            f"{self.size:.4f} adet, nominal {self.notional_usd:.2f}, "
            f"risk {self.risk_usd:.2f}, marj {self.margin_required_usd:.2f}"
        )
        if self.fx_rate != 1.0:
            text += (
                f"  (hesap biriminde: nominal {self.notional_account:.2f}, "
                f"risk {self.risk_account:.2f}, kur {self.fx_rate:.4f})"
            )
        if self.leverage_capped:
            text += f"  [kaldirac tavaninda kirpildi: {self.requested_size:.4f} -> {self.size:.4f}]"
        return text


def calculate_size(
    signal: Signal,
    equity: float,
    cfg: RiskConfig,
    margin_rate: float | None = None,
    min_deal_size: float = 0.0,
    deal_size_step: float = 0.0,
    regime_multiplier: float = 1.0,
    leverage_multiplier: float = 1.0,
    fx_rate: float = 1.0,
    max_leverage: float | None = None,
    existing_notional_account: float = 0.0,
    max_position_leverage: float | None = None,
    max_margin_used_pct: float | None = None,
    existing_margin_account: float = 0.0,
) -> PositionSize:
    """Bir sinyal icin pozisyon boyutu.

    PARA BIRIMI UYUSMAZLIGI (olculen gercek durum):
      Hesap CHF, enstruman USD fiyatli. `equity` hesap para
      biriminde, `stop_distance` ise enstruman para biriminde gelir.
      Ikisini dogrudan bolmek BOYUT DEGIL, anlamsiz bir sayi uretir.

      Olculdu: demo hesap 2.000 CHF, AAPL 319,88 USD. Kur ~1.25
      olduguna gore bu, pozisyon boyutunda ~%25 sistematik hata
      demektir — ve hata sessizdir, cunku sonuc makul GORUNUR.

      `fx_rate` bunu duzeltir: hesap para biriminden enstruman para
      birimine cevirir (1 hesap birimi = fx_rate enstruman birimi).
      Ayni para birimindeyse 1.0.

    Args:
        margin_rate: brokerin bu enstrumanda istedigi marj orani
            (0.20 = 5:1). Bilinmiyorsa config'teki muhafazakar varsayilan.
        min_deal_size / deal_size_step: brokerin lot kisitlari. Bunlar
            2.000 $ sermayede belirleyici olabilir: min lot buyukse
            hesaplanan boyut yuvarlandiginda risk limiti asilir — bu
            durumda islem YAPILMAZ, boyut zorlanmaz.
        regime_multiplier: Bolum 8.3 (yuksek volatilitede 0.5x).
        leverage_multiplier: Bolum 12 dinamik kaldirac ciktisi.
        fx_rate: hesap -> enstruman para birimi kuru. CHF hesapta USD
            hisse alirken 1 CHF kac USD ediyorsa o. Bilinmiyorsa
            cagiran taraf ISLEMI YAPMAMALIDIR; buradaki 1.0
            varsayilani yalnizca ayni para birimi icindir.
        max_leverage: brut kaldirac tavani. Verilirse boyut bu tavana
            KIRPILIR; verilmezse kaldirac hic dikkate alinmaz.
        existing_notional_account: acik pozisyonlarin toplam nominali
            (hesap para biriminde). Tavan portfoy geneline uygulanir.
        max_position_leverage: TEK pozisyonun alabilecegi en fazla
            kaldirac. Portfoy tavanindan ayridir ve onu tamamlar.
        max_margin_used_pct: brokerde kullanilabilecek marjin ozkaynaga
            orani. Kaldirac tavanindan FARKLI bir olcudur: kaldirac
            nominal/ozkaynak, bu ise marj/ozkaynak.
        existing_margin_account: acik pozisyonlarin tuttugu marj.

    KALDIRAC TAVANI BOYUTU KIRPAR, ISLEMI IPTAL ETMEZ.

      Bu fonksiyon onceden kaldiracdan TAMAMEN habersizdi: boyutu
      yalnizca risk butcesinden hesapliyor, sonucu risk motoruna
      veriyordu. Motor da nominal tavani asiyorsa SINYALI TUMDEN
      REDDEDIYORDU. Iki ayar arasindaki iliski sabit oldugu icin

          kaldirac = risk_pct / stop_pct

      bu, `max_leverage`i sessizce bir MINIMUM STOP MESAFESI
      filtresine ceviriyordu:

          risk %30, tavan 3.0x  ->  stop girisin %10'undan yakinsa RED

      Olculen stop mesafeleri (2026-09-10): gunluk mumda medyan
      %3.8-7.8, 15dk mumda medyan %0.7-0.8. Yani gun ici her sinyal ve
      gunluk sinyallerin yarisi, "kaldirac limiti" adi altinda
      eleniyordu. Somut sonucu: sistem acik gorunuyor, her turda aday
      buluyor, hicbirini alamiyordu.

      KIRPMA HER ZAMAN GUVENLI YONDEDIR: kirpilmis pozisyon
      hedeflenenden KUCUKTUR, yani riski de dusuktur. Alternatifi
      (tumden red) bu projenin tekrar tekrar yazdigi en pahali ariza
      turudur — sistem bozuk degildir, yalnizca DURUR.

      Kirpma SESSIZ DEGILDIR: `leverage_capped` ve `requested_size`
      ile raporlanir, cunku gerceklesen risk hedeflenen risk degildir
      ve kalibrasyon dogru girdiyle beslenmelidir.

      Risk motorundaki nominal kapisi YERINDE DURUR (savunmali
      derinlik): burasi kirpmayi unutursa orasi yakalar.

    TEK POZISYON TAVANI — "ilk sinyal her seyi yemesin".

      Yalnizca portfoy tavanina kirpmak yeni bir sorun uretti ve
      10 Eylul'de somut olarak yasandi: gunun ILK uygun sinyali kalan
      TUM kaldirac butcesini aliyor. TJX tek basina 3.0x'in 2.09x'ini
      aldi ve geriye 17 CHF kaldi — sistem "8 eszamanli pozisyon"
      ayariyla calisirken pratikte TEK pozisyona bagli kaldi.

      Bu tavan onu engeller. Degeri TUREVDIR, ayri bir dugme degil:

          tek_pozisyon_tavani = max_leverage / max_concurrent_positions

      Boylece `max_concurrent_positions` ilk kez GERCEKTEN bir sey
      ifade eder. Onceden yalnizca bir sayaçti ve kaldirac tavani ondan
      cok once baglayinca fiilen olu bir ayardi: 8 yaziyordu, 1
      calisiyordu.

      OLCULEN ETKISI (earnings_drift stop dagilimi, n=311, %6 risk):
          medyan sinyal (stop %7.35) 0.82x ister -> 3.7 pozisyon sigar
          en dar sinyal (stop %4.81) 1.25x ister -> tavanin %42'si
      4 slot ile tek pozisyon tavani 0.75x olur: dar stoplu sinyal
      kirpilir, genis stoplu sinyal (0.42x) hic etkilenmez.
    """
    if equity <= 0:
        return PositionSize(0, 0, 0, 0, 0, False, "ozkaynak sifir veya negatif")

    stop_distance = signal.stop_distance
    if stop_distance <= 0:
        return PositionSize(0, 0, 0, 0, 0, False, "stop mesafesi sifir")

    # Anormal dar stop korumasi: gurultuye takilan stop, risk hesabini
    # dogru ama pozisyonu absurt buyuk yapar.
    min_distance = signal.entry_price * cfg.min_stop_distance_pct
    if stop_distance < min_distance:
        return PositionSize(
            0, 0, 0, stop_distance, 0, False,
            f"stop mesafesi {stop_distance:.4f} minimum {min_distance:.4f} altinda",
        )

    if fx_rate <= 0:
        return PositionSize(
            0, 0, 0, stop_distance, 0, False,
            "kur bilinmiyor — para birimi cevrilemeden boyut hesaplanamaz",
        )

    # Risk butcesi HESAP para biriminde hesaplanir (limitler oradadir),
    # sonra ENSTRUMAN para birimine cevrilir (stop mesafesi orada).
    risk_budget = equity * cfg.risk_per_trade_pct * max(0.0, regime_multiplier) * max(0.0, leverage_multiplier)
    if risk_budget <= 0:
        return PositionSize(0, 0, 0, stop_distance, 0, False, "risk butcesi sifire indirgendi")

    risk_budget_instrument = risk_budget * fx_rate
    raw_size = risk_budget_instrument / stop_distance

    # --- KALDIRAC TAVANINA KIRP (lot yuvarlamasindan ONCE) ---
    #
    # Sira onemli: once kirp, sonra lot adimina yuvarla. Ters sirada
    # yuvarlama tavanin bir tik ustune cikarabilir ve risk motoru yine
    # reddederdi.
    requested_size = raw_size
    leverage_capped = False
    if max_leverage is not None and max_leverage > 0:
        # Tavan HESAP para biriminde tanimli (ozkaynak orada).
        headroom_account = max_leverage * equity - max(0.0, existing_notional_account)
        if headroom_account <= 0:
            return PositionSize(
                0, 0, 0, stop_distance, 0, False,
                f"kaldirac tavani ({max_leverage:.2f}x) acik pozisyonlarla zaten dolu "
                f"— yeni pozisyona yer yok",
                requested_size=requested_size,
            )
        max_size = (headroom_account * fx_rate) / signal.entry_price

        # TEK POZISYON TAVANI: portfoyde yer olsa bile bir pozisyon
        # butcenin tamamini alamaz. Ikisinden HANGISI DARSA o gecerli.
        if max_position_leverage is not None and max_position_leverage > 0:
            per_position = (max_position_leverage * equity * fx_rate) / signal.entry_price
            max_size = min(max_size, per_position)

        if raw_size > max_size:
            raw_size = max_size
            leverage_capped = True

    # --- MARJ TAMPONUNA DA KIRP ---
    #
    # Kaldirac tavani ve marj tamponu FARKLI olculerdir ve ikisi de
    # baglayabilir: kaldirac nominal/ozkaynak, marj ise brokerin
    # bloke ettigi teminat/ozkaynak. Enstrumanin marj orani
    # degistikce ikisi ayrisir (hisse %20, kripto %50).
    #
    # BURASI DA KIRPAR, REDDETMEZ — kaldirac kirpmasiyla ayni gerekce.
    # Olculdu (2026-09-14): marj %49.5'teyken tam boy yeni pozisyon
    # %74.5 yapiyordu ve limit %70 oldugu icin islem TUMDEN
    # reddediliyordu. Oysa %20.5 puanlik yer vardi — yani daha kucuk
    # bir pozisyon rahatca siğardi.
    #
    # Tampon KORUNUR: kirpilan boyut limiti tam doldurur, asmaz.
    rate_for_margin = cfg.default_margin_rate if margin_rate is None else margin_rate
    if max_margin_used_pct is not None and rate_for_margin > 0:
        margin_room = max_margin_used_pct * equity - max(0.0, existing_margin_account)
        if margin_room <= 0:
            return PositionSize(
                0, 0, 0, stop_distance, 0, False,
                f"marj tamponu ({max_margin_used_pct:.0%}) acik pozisyonlarla "
                "zaten dolu — yeni pozisyona yer yok",
                requested_size=requested_size,
            )
        max_by_margin = (margin_room / rate_for_margin * fx_rate) / signal.entry_price
        if raw_size > max_by_margin:
            raw_size = max_by_margin
            leverage_capped = True

    # Broker lot kisitlari: ASAGI yuvarla. Yukari yuvarlamak risk
    # limitini asmak demektir; limit asilmaz, islem yapilmaz.
    size = raw_size
    if deal_size_step > 0:
        size = _floor_to_step(size, deal_size_step)
    if min_deal_size > 0 and size < min_deal_size:
        implied_risk = min_deal_size * stop_distance
        capped_note = (
            f" (boyut kaldirac tavaninda {requested_size:.4f} -> {raw_size:.4f} kirpilmisti)"
            if leverage_capped else ""
        )
        return PositionSize(
            0, 0, 0, stop_distance, 0, False,
            f"minimum lot {min_deal_size} bu stopla {implied_risk:.2f} $ risk demek, "
            f"butce {risk_budget:.2f} $ — islem yapilmaz{capped_note}",
            leverage_capped=leverage_capped, requested_size=requested_size,
        )
    if size <= 0:
        return PositionSize(
            0, 0, 0, stop_distance, 0, False, "yuvarlama sonrasi boyut sifir",
            leverage_capped=leverage_capped, requested_size=requested_size,
        )

    notional = size * signal.entry_price
    actual_risk = size * stop_distance
    rate = cfg.default_margin_rate if margin_rate is None else margin_rate
    margin = notional * rate

    return PositionSize(
        size=size,
        notional_usd=notional,
        risk_usd=actual_risk,
        stop_distance=stop_distance,
        margin_required_usd=margin,
        is_viable=True,
        fx_rate=fx_rate,
        leverage_capped=leverage_capped,
        requested_size=requested_size,
    )


def atr_stop_price(entry: float, atr: float, direction: Direction, multiple: float) -> float:
    """ATR bazli stop fiyati."""
    if atr <= 0:
        raise ValueError("ATR pozitif olmali")
    return entry - direction.sign * multiple * atr


def risk_reward_after_costs(
    signal: Signal, size: float, cost_usd: float
) -> float:
    """Maliyet dusuldukten sonraki odul/risk.

    Maliyet ONCESI odul/risk yanilticidir: 2:1 gorunan bir islem,
    spread sonrasi 1.4:1 olabilir (Bolum 3.3).
    """
    reward = signal.target_distance * size - cost_usd
    risk = signal.stop_distance * size + cost_usd
    return reward / risk if risk > 0 else 0.0
