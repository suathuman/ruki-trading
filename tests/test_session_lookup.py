"""Seans esleme testleri — UC KEZ YAZILAN HATANIN KALICI KILIDI.

Bu hata projede uc kez bagimsiz olarak yazildi (pead.py, event_study.py,
intraday_gap.py). Her seferinde ayni naif kalip:

    idx = index.get(day) or index[min(d for d in index if d > day)]

Kalip masum gorunur ama veri penceresinden ONCEKI her olayi serinin ILK
gunune esler. Olculen sonuclar:
  - PEAD: 2012-2020 dosyalamalari 2020 Eylul'une yigildi -> sahte +%2
  - intraday: 210 olay yerine 8.654 olay

Bu testler o kalibin bir daha girmesini engeller.
"""

from __future__ import annotations

from datetime import date

from src.utils.session_lookup import (
    DEFAULT_MAX_LOOKAHEAD_DAYS,
    next_session_after,
    session_index,
)

# 2026-03-02 Pazartesi ... 2026-03-06 Cuma
WEEK = {
    date(2026, 3, 2): 10,
    date(2026, 3, 3): 11,
    date(2026, 3, 4): 12,
    date(2026, 3, 5): 13,
    date(2026, 3, 6): 14,
}


# --- session_index -------------------------------------------------------


def test_tam_eslesme():
    assert session_index(WEEK, date(2026, 3, 4)) == 12


def test_hafta_sonu_ileri_bakar():
    """Cumartesi -> Pazartesi (2 gun)."""
    assert session_index(WEEK, date(2026, 2, 28)) == 10


def test_uzun_tatil_hafta_sonu():
    """Cuma tatil olsa bile 5 gun icinde bir seans bulunur."""
    sparse = {date(2026, 3, 6): 99}
    assert session_index(sparse, date(2026, 3, 2)) == 99


def test_PENCERE_DISI_TARIH_NONE_DONER():
    """KRITIK: bu, uc kez yazilan hatanin ta kendisi.

    Veri penceresinden cok onceki bir tarih, pencerenin ILK gunune
    ESLENMEMELI — atlanmali.
    """
    assert session_index(WEEK, date(2012, 5, 1)) is None
    assert session_index(WEEK, date(2020, 1, 1)) is None


def test_cok_ileri_tarih_none():
    assert session_index(WEEK, date(2026, 12, 1)) is None


def test_ileri_bakis_siniri_uygulanir():
    """Tam sinirda eslesir, bir gun otesinde eslesmez."""
    single = {date(2026, 3, 10): 1}
    limit = DEFAULT_MAX_LOOKAHEAD_DAYS
    assert session_index(single, date(2026, 3, 10) - __import__("datetime").timedelta(days=limit)) == 1
    assert session_index(
        single, date(2026, 3, 10) - __import__("datetime").timedelta(days=limit + 1)
    ) is None


def test_bos_indeks():
    assert session_index({}, date(2026, 3, 2)) is None


def test_ozel_sinir():
    assert session_index(WEEK, date(2026, 2, 28), max_lookahead_days=1) is None
    assert session_index(WEEK, date(2026, 2, 28), max_lookahead_days=2) == 10


# --- next_session_after --------------------------------------------------


def test_sonraki_seans_kendisini_DAHIL_ETMEZ():
    """Kapanis sonrasi olayda ilk islem firsati T+1'dir; T degil."""
    assert next_session_after(WEEK.keys(), date(2026, 3, 3)) == date(2026, 3, 4)


def test_sonraki_seans_hafta_sonunu_atlar():
    """Cuma kapanis sonrasi -> Pazartesi."""
    extended = dict(WEEK)
    extended[date(2026, 3, 9)] = 15
    assert next_session_after(extended.keys(), date(2026, 3, 6)) == date(2026, 3, 9)


def test_sonraki_seans_PENCERE_DISINDA_NONE():
    """KRITIK: intraday penceresinden onceki dosyalama, pencerenin ilk
    gunune eslenmemeli (olculen hata: 210 yerine 8.654 olay)."""
    assert next_session_after(WEEK.keys(), date(2021, 6, 1)) is None


def test_sonraki_seans_liste_ve_set_kabul_eder():
    assert next_session_after(list(WEEK.keys()), date(2026, 3, 3)) == date(2026, 3, 4)
    assert next_session_after(set(WEEK.keys()), date(2026, 3, 3)) == date(2026, 3, 4)


def test_sonraki_seans_bos_kume():
    assert next_session_after(set(), date(2026, 3, 2)) is None


# --- Kullanim yerlerinde gercekten cagriliyor mu -------------------------


def test_analiz_modulleri_paylasimli_yardimciyi_kullanir():
    """Kalibin yeniden yazilmadigini dogrular.

    Uc modul de kendi kopyasini tutmak yerine tek kaynagi kullanmali;
    aksi halde hata dorduncu kez yazilir.
    """
    import inspect

    from src.analysis import event_study, intraday_gap, pead

    for module in (pead, event_study, intraday_gap):
        source = inspect.getsource(module)
        assert "session_lookup" in source or "_session_index" in source, (
            f"{module.__name__} paylasimli seans esleyicisini kullanmiyor"
        )
        # Naif kalip geri gelmemeli
        assert "min(later)" not in source, f"{module.__name__} naif kalibi geri getirmis"
        assert "min(candidates)" not in source, f"{module.__name__} naif kalibi geri getirmis"
