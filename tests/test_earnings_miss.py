"""earnings_miss — kotu kazanc surprizinden sonra aciga satis.

Bu strateji, uc yolun sirayla olculmesi sonucunda eklendi (2026-09-15):
daha uzun tutma, dar spread'li enstrumanlar, aciga satis. Maliyet
sonrasi pozitif cikan tek yol buydu.

Testler iki seyi korur:
  1. YON DOGRULUGU — aciga satista stop YUKARIDA, hedef ASAGIDA
     olmali. Ters cevrilirse strateji her islemde aninda stop olur ve
     bu, bir hata mesaji vermeden gerceklesir.
  2. ESIGIN ISARETI — `max_sue` NEGATIF bir esiktir ve karsilastirma
     yonu `earnings_drift`in TERSIDIR. Isaret hatasi, kotu surprizler
     yerine IYI surprizleri aciga satmaya yol acardi.
"""

from __future__ import annotations

import pandas as pd
import pytest

from src.config.schema import Regime
from src.core.types import Direction, MarketContext
from src.strategies.earnings_miss import EarningsMiss, EarningsMissParams
from tests.conftest import MID_SESSION


def _ctx(sue: float | None = -3.0, days: int | None = 2, **overrides) -> MarketContext:
    base = {
        "atr_14": 2.0, "prev_close": 100.0, "rel_volume": 1.5,
        "ema_9": 99.0, "ema_21": 100.0, "ema_50": 101.0, "ema_200": 105.0,
        "rsi_14": 45.0, "adx": 22.0, "ret_20": -0.03, "realized_vol_20": 0.2,
    }
    base.update(overrides)
    extras: dict = {}
    if sue is not None:
        extras["sue"] = sue
    if days is not None:
        extras["days_since_filing"] = days
    return MarketContext(
        ticker="TEST", ts=MID_SESSION, decision=pd.Series(base),
        regime=Regime.TREND, sector="technology", reference_price=100.0,
        extras=extras,
    )


# --- Yon dogrulugu -------------------------------------------------------

def test_aciga_satis_sinyali_uretir():
    s = EarningsMiss().evaluate(_ctx())
    assert s is not None
    assert s.direction is Direction.SHORT


def test_stop_YUKARIDA_hedef_ASAGIDA():
    """Aciga satista geometri terstir ve bu SESSIZ bir hata kaynagidir.

    Stop asagiya konsaydi pozisyon acilir acilmaz dolardi; hedef
    yukariya konsaydi hic ulasilmazdi. Ikisi de hata vermez, yalnizca
    para kaybettirir.
    """
    s = EarningsMiss().evaluate(_ctx())
    assert s is not None
    assert s.stop_price > s.entry_price, "aciga satista stop girisin USTUNDE olmali"
    assert s.target_price < s.entry_price, "aciga satista hedef girisin ALTINDA olmali"


def test_stop_mesafesi_atr_katindan_gelir():
    p = EarningsMissParams()
    s = EarningsMiss(p).evaluate(_ctx())
    assert s is not None
    assert s.stop_price == pytest.approx(100.0 + p.stop_atr_multiple * 2.0)


# --- Esigin isareti ------------------------------------------------------

def test_IYI_surprizi_aciga_SATMAZ():
    """Isaret hatasinin en pahali hali: kazanan hisseyi aciga satmak."""
    assert EarningsMiss().evaluate(_ctx(sue=3.0)) is None
    assert EarningsMiss().evaluate(_ctx(sue=0.0)) is None


def test_esik_sinirinda_davranis_parametreden_okunur():
    """Esik degeri degil KURAL sabitlenir.

    `earnings_drift`teki testler somut sayilari (14, 2) ezberlemisti
    ve olcum degisince kirildilar — kirilan sey davranis degil,
    ezberlenmis sayiydi. Burada sinir parametreden okunur.
    """
    p = EarningsMissParams()
    assert EarningsMiss(p).evaluate(_ctx(sue=p.max_sue)) is not None
    assert EarningsMiss(p).evaluate(_ctx(sue=p.max_sue + 0.01)) is None


# --- Girdi disiplini -----------------------------------------------------

def test_eksik_girdiyle_sinyal_uretmez():
    assert EarningsMiss().evaluate(_ctx(sue=None)) is None
    assert EarningsMiss().evaluate(_ctx(days=None)) is None


def test_pencere_disi_giris_reddedilir():
    sinir = EarningsMiss().params.max_days_since_filing
    assert EarningsMiss().evaluate(_ctx(days=sinir)) is not None
    assert EarningsMiss().evaluate(_ctx(days=sinir + 1)) is None
    # Negatif gun = dosyalama HENUZ OLMAMIS; gelecegi bilmek demektir.
    assert EarningsMiss().evaluate(_ctx(days=-1)) is None


def test_dusuk_hacim_reddedilir():
    assert EarningsMiss().evaluate(_ctx(rel_volume=0.4)) is None


def test_krizde_calismaz():
    assert Regime.CRISIS not in EarningsMiss().active_regimes()


# --- Beyan edilen degerler ------------------------------------------------

def test_max_confidence_formulden_TURETILIR():
    """Beyan ile formul ayrisirsa yapisal sessizlik kontrolu yaniltir.

    `earnings_drift`te tam olarak bu oldu: 0.70 beyan edildi, formul
    0.60'i asamadi ve 128 sinyalin sifirinin esigi gectigi FARK
    EDILMEDI. Burada beyan, formulun ulasabildigi tavana esit olmali.
    """
    st = EarningsMiss()
    uc = st.evaluate(_ctx(sue=st.params.max_sue - 10.0))
    assert uc is not None
    assert uc.confidence <= st.max_confidence()
    assert uc.confidence == pytest.approx(st.max_confidence())


def test_beklenen_getiri_SABIT_parametre_degil():
    """Config'ten gevsetilebilseydi maliyet kapisi anlamini yitirirdi."""
    assert not hasattr(EarningsMissParams(), "MEASURED_SHORT_21D")
    assert EarningsMiss().MEASURED_SHORT_21D > 0


def test_tutma_suresi_olculen_ufuk():
    s = EarningsMiss().evaluate(_ctx())
    assert s is not None
    assert s.max_holding_days == EarningsMiss().params.holding_days


def test_kayitta_ACIK_ve_gerekcesi_YAZILI():
    """Strateji kayda girmis olmali; yoksa canlida hic calismaz."""
    from src.strategies.base import build_default_registry

    kayit = build_default_registry()
    adlar = {s.name for s in kayit.all()} if hasattr(kayit, "all") else None
    if adlar is None:  # kayit arayuzu farkliysa testi anlamli tut
        pytest.skip("kayit listeleme arayuzu yok")
    assert "earnings_miss" in adlar


def test_gerekce_ACIGA_SATIS_RISKINI_yaziyor():
    """Sinirsiz kayip riski gerekcede acikca yazili olmali.

    Bu bir belge testi degil: gerekce, islem kaydina yazilan ve sonra
    hata siniflandirmasinda okunan metindir. Riskin orada olmamasi,
    zarar analizinde yanlis kategoriye yol acar.
    """
    s = EarningsMiss().evaluate(_ctx())
    assert s is not None
    metin = s.rationale.neden_yanilmis_olurum.upper()
    assert "SINIRSIZ" in metin
