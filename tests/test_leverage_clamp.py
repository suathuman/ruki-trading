"""Kaldirac tavani boyutu KIRPAR, sinyali reddetmez.

YAKALANAN GERCEK ARIZA (2026-09-10, canli demo):
  Yeniden baslatmadan sonra her aday su satirla eleniyordu:

      TJX risk motorunda elendi:
          RED [position_limit]: brut kaldirac 5.35x > limit 3.00x

  Sebep `calculate_size`in kaldiracdan TAMAMEN habersiz olmasiydi:
  boyutu yalnizca risk butcesinden hesapliyor, risk motoru da nominal
  tavani asiyorsa sinyali TUMDEN reddediyordu.

  Iki ayar arasindaki iliski sabittir:

      kaldirac = risk_pct / stop_pct

  Yani `max_leverage` sessizce bir MINIMUM STOP MESAFESI filtresine
  donusuyordu:

      risk %30, tavan 3.0x  ->  stop girisin %10'undan yakinsa RED

  OLCULEN stop mesafeleri (2026-09-10, DB'deki gercek veri):
      gunluk mum : medyan %3.76 (mean_reversion) - %7.75 (trend_breakout)
      15dk mum   : medyan %0.67 - %0.82

  Yani gun ici HER sinyal ve gunluk sinyallerin yarisi, "kaldirac
  limiti" adi altinda eleniyordu. Sistem acik gorunuyor, her turda
  aday buluyor, hicbirini alamiyordu.

KURAL: tavan boyutu kucultur. Kirpilmis pozisyon hedeflenenden
KUCUKTUR, yani riski de dusuktur — kirpma her zaman guvenli yondedir.
Ve kirpma SESSIZ DEGILDIR: `leverage_capped` ile raporlanir, cunku
gerceklesen risk hedeflenen risk degildir.
"""

from __future__ import annotations

import pytest

from src.risk.sizing import calculate_size
from tests.conftest import make_signal


EQUITY = 2000.0


def _size(cfg, *, stop_pct: float, max_leverage: float | None, existing: float = 0.0):  # noqa: ANN001
    """Verili stop mesafesiyle boyut hesaplar."""
    entry = 100.0
    signal = make_signal(entry=entry, stop=entry * (1 - stop_pct))
    return calculate_size(
        signal, EQUITY, cfg,
        margin_rate=0.20,
        max_leverage=max_leverage,
        existing_notional_account=existing,
    )


@pytest.fixture
def risk30(config):
    """%30 risk — demo'nun hedef arayici ayari."""
    return config.risk.model_copy(update={"risk_per_trade_pct": 0.30})


def test_dar_stop_reddedilmez_kirpilir(risk30):
    """ASIL ARIZA: %2 stop + %30 risk = 15x. Tavan 3.0x -> KIRP, REDDETME."""
    size = _size(risk30, stop_pct=0.02, max_leverage=3.0)

    assert size.is_viable, f"dar stoplu sinyal reddedildi: {size.reason}"
    assert size.leverage_capped, "kirpma bayragi kalkmadi"
    assert size.notional_account == pytest.approx(3.0 * EQUITY, rel=1e-6), (
        "boyut tam olarak tavana kirpilmali"
    )
    # Kirpma oncesi 15x isteniyordu; fark gorunur kalmali.
    assert size.requested_size > size.size


def test_kirpilan_islem_hedeflenenden_AZ_risk_alir(risk30):
    """Kirpma her zaman GUVENLI yondedir."""
    size = _size(risk30, stop_pct=0.02, max_leverage=3.0)

    hedeflenen_risk = EQUITY * 0.30
    assert size.risk_account < hedeflenen_risk, (
        "kirpilmis pozisyon hedeflenen riskten fazla risk aliyor"
    )
    # 3.0x nominal x %2 stop = ozkaynagin %6'si.
    assert size.risk_account == pytest.approx(EQUITY * 0.06, rel=1e-6)


def test_genis_stop_kirpilmaz(risk30):
    """Tavani zaten asmayan sinyale DOKUNULMAZ."""
    # %30 risk / %15 stop = 2.0x -> 3.0x tavanin altinda.
    size = _size(risk30, stop_pct=0.15, max_leverage=3.0)

    assert size.is_viable
    assert not size.leverage_capped
    assert size.risk_account == pytest.approx(EQUITY * 0.30, rel=1e-6)


def test_acik_pozisyonlar_tavandan_dusulur(risk30):
    """Tavan portfoy geneline uygulanir, tek pozisyona degil."""
    # Tavan 3.0x = 6.000; 5.000'i zaten kullanilmis -> 1.000 kaldi.
    size = _size(risk30, stop_pct=0.02, max_leverage=3.0, existing=5000.0)

    assert size.is_viable
    assert size.leverage_capped
    assert size.notional_account == pytest.approx(1000.0, rel=1e-6)


def test_tavan_doluysa_islem_yok(risk30):
    """Yer kalmadiysa DURUST cevap: sifir boyut, sebebi yazili."""
    size = _size(risk30, stop_pct=0.02, max_leverage=3.0, existing=6000.0)

    assert not size.is_viable
    assert "kaldirac tavani" in size.reason


def test_tavan_verilmezse_davranis_degismez(risk30):
    """Geriye donuk uyum: `max_leverage` yoksa kaldirac hic bakilmaz."""
    size = _size(risk30, stop_pct=0.02, max_leverage=None)

    assert size.is_viable
    assert not size.leverage_capped
    assert size.risk_account == pytest.approx(EQUITY * 0.30, rel=1e-6)


def test_gun_ici_stop_mesafesi_gecebilir(risk30):
    """OLCULEN gun ici stop (%0.8 medyan) artik sinyal uretebilmeli.

    Kirpma olmadan bu sinyal 37.5x kaldirac istiyordu ve KESIN
    reddediliyordu — gun ici al-sat'in yapisal olarak imkansiz
    olmasinin sebebi buydu.
    """
    size = _size(risk30, stop_pct=0.008, max_leverage=3.0)

    assert size.is_viable, f"gun ici sinyal hala gecemiyor: {size.reason}"
    assert size.leverage_capped
    assert size.notional_account == pytest.approx(3.0 * EQUITY, rel=1e-6)


# ── Tek pozisyon tavani: "ilk sinyal her seyi yemesin" ──────────────
#
# YAKALANAN YAN ETKI (2026-09-10):
#   Yalnizca PORTFOY tavanina kirpmak yeni bir sorun uretti: gunun ILK
#   uygun sinyali kalan TUM kaldirac butcesini aliyor. Canlida somut
#   olarak yasandi — TJX tek basina 3.0x'in 2.09x'ini aldi, geriye
#   17 CHF kaldi ve sistem "8 eszamanli pozisyon" ayariyla calisirken
#   pratikte TEK pozisyona bagli kaldi.
#
#   Tavan TURETILIR, ayri bir dugme degil:
#       tek_pozisyon_tavani = max_leverage / max_concurrent_positions
#   Boylece `max_concurrent_positions` ilk kez gercekten bir sey ifade
#   eder; onceden yalnizca bir sayacti ve kaldirac tavani ondan cok
#   once bagladigi icin olu bir ayardi.


@pytest.fixture
def risk6(config):
    """%6 risk, 4 eszamanli — olculen ayar (bkz. demo.yaml)."""
    return config.risk.model_copy(
        update={"risk_per_trade_pct": 0.06, "max_concurrent_positions": 4}
    )


def _size6(cfg, *, stop_pct: float, existing: float = 0.0, slots: int = 4):  # noqa: ANN001
    entry = 100.0
    signal = make_signal(entry=entry, stop=entry * (1 - stop_pct))
    return calculate_size(
        signal, EQUITY, cfg, margin_rate=0.20,
        max_leverage=3.0, existing_notional_account=existing,
        max_position_leverage=3.0 / slots,
    )


def test_tek_sinyal_butcenin_tamamini_alamaz(risk6):
    """ASIL KORUMA: dar stoplu sinyal 1.25x ister, 0.75x alir."""
    # OLCULEN p10 stop: %4.81 -> %6/%4.81 = 1.25x ister.
    size = _size6(risk6, stop_pct=0.0481)

    assert size.is_viable
    assert size.leverage_capped
    assert size.notional_account == pytest.approx(0.75 * EQUITY, rel=1e-6), (
        "tek pozisyon tavani uygulanmadi — ilk sinyal butceyi yiyor"
    )


def test_genis_stoplu_sinyal_etkilenmez(risk6):
    """OLCULEN p90 stop (%14.26) 0.42x ister — tavanin cok altinda."""
    size = _size6(risk6, stop_pct=0.1426)

    assert size.is_viable
    assert not size.leverage_capped
    assert size.risk_account == pytest.approx(EQUITY * 0.06, rel=1e-6)


def test_dort_pozisyon_gercekten_sigar(risk6):
    """`max_concurrent_positions: 4` artik GERCEK bir vaat.

    Dar stoplu (yani en obur) sinyallerden dort tane ust uste gelse
    bile hepsi sigar — cunku her biri en fazla 0.75x alabilir.
    """
    kullanilan = 0.0
    for sira in range(4):
        size = _size6(risk6, stop_pct=0.0481, existing=kullanilan)
        assert size.is_viable, f"{sira + 1}. pozisyon acilamadi: {size.reason}"
        kullanilan += size.notional_account

    assert kullanilan == pytest.approx(3.0 * EQUITY, rel=1e-6)

    # BESINCI sigmaz — tavan tavandir.
    besinci = _size6(risk6, stop_pct=0.0481, existing=kullanilan)
    assert not besinci.is_viable
    assert "kaldirac tavani" in besinci.reason


def test_slot_sayisi_artarsa_pozisyon_kuculur(risk6):
    """8 slot tavani 0.375x yapar ve MEDYAN sinyali bile yarilar.

    Bu testin varligi kasitli: `max_concurrent_positions`i buyutmek
    bedava degildir, risk_per_trade_pct'yi sessizce anlamsizlastirir.
    """
    # OLCULEN medyan stop %7.35 -> %6/%7.35 = 0.82x ister.
    dort = _size6(risk6, stop_pct=0.0735, slots=4)
    sekiz = _size6(risk6, stop_pct=0.0735, slots=8)

    assert dort.notional_account == pytest.approx(0.75 * EQUITY, rel=1e-6)
    assert sekiz.notional_account == pytest.approx(0.375 * EQUITY, rel=1e-6)
    assert sekiz.risk_account < dort.risk_account / 1.9


# ── Marj tamponu da KIRPAR, reddetmez ───────────────────────────────
#
# YAKALANAN KUSUR (2026-09-14): kaldirac kirpmasi eklendikten sonra
# ayni desen MARJ kapisinda kaldi. Olculdu: marj %49.5'teyken tam boy
# yeni pozisyon %74.5 yapiyordu, limit %70 oldugu icin islem TUMDEN
# reddediliyordu — oysa %20.5 puanlik yer vardi ve daha kucuk bir
# pozisyon rahatca sigardi.
#
# Kaldirac ve marj FARKLI olculerdir: kaldirac nominal/ozkaynak, marj
# brokerin bloke ettigi teminat/ozkaynak. Enstrumanin marj orani
# degistikce ayrisirlar (hisse %20, kripto %50).


def _size_marj(cfg, *, stop_pct, margin_rate=0.20, mevcut_marj=0.0, limit=0.70):  # noqa: ANN001
    entry = 100.0
    signal = make_signal(entry=entry, stop=entry * (1 - stop_pct))
    return calculate_size(
        signal, EQUITY, cfg, margin_rate=margin_rate,
        max_leverage=5.0, max_position_leverage=1.25,
        max_margin_used_pct=limit, existing_margin_account=mevcut_marj,
    )


def test_marj_tamponu_REDDETMEZ_kirpar(risk6):
    """ASIL KUSUR: yer varken islem tumden reddediliyordu."""
    # Ozkaynagin %49.5'i marjda: 2.000 x 0.495 = 990
    size = _size_marj(risk6, stop_pct=0.05, mevcut_marj=0.495 * EQUITY)

    assert size.is_viable, f"marjda yer varken islem reddedildi: {size.reason}"
    assert size.leverage_capped
    # Kalan yer: (%70 - %49.5) x 2.000 = 410 marj -> %20 oranla 2.050 nominal
    assert size.notional_account == pytest.approx(410.0 / 0.20, rel=1e-6)


def test_kirpma_tamponu_KORUR(risk6):
    """Kirpilan boyut limiti tam doldurur, ASMAZ."""
    limit, mevcut = 0.70, 0.495 * EQUITY
    size = _size_marj(risk6, stop_pct=0.05, mevcut_marj=mevcut, limit=limit)

    toplam_marj = mevcut + size.margin_required_account
    assert toplam_marj <= limit * EQUITY * (1 + 1e-9), "kirpma tamponu asti"
    assert toplam_marj == pytest.approx(limit * EQUITY, rel=1e-6)


def test_marj_dolusa_DURUST_cevap(risk6):
    """Yer kalmadiysa sifir boyut ve sebebi yazili."""
    size = _size_marj(risk6, stop_pct=0.05, mevcut_marj=0.70 * EQUITY)

    assert not size.is_viable
    assert "marj tamponu" in size.reason


def test_yuksek_marjli_enstruman_DAHA_ERKEN_baglar(risk6):
    """Kripto marji %50 — ayni nominal iki buyuk kat marj tutar.

    Kaldirac tavani gecilse bile marj tamponu baglayabilir; ikisinin
    ayri olcu olmasinin sebebi tam olarak budur.
    """
    hisse  = _size_marj(risk6, stop_pct=0.05, margin_rate=0.20, mevcut_marj=0.30 * EQUITY)
    kripto = _size_marj(risk6, stop_pct=0.05, margin_rate=0.50, mevcut_marj=0.30 * EQUITY)

    assert hisse.is_viable and kripto.is_viable
    assert kripto.notional_account < hisse.notional_account, (
        "yuksek marjli enstrumanda pozisyon kuculmedi"
    )
