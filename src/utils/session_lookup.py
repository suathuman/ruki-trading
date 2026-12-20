"""Olay tarihini seans indeksine eslemenin TEK dogru yolu.

NEDEN AYRI BIR MODUL:
  Bu hata bu projede UC KEZ bagimsiz olarak yazildi:

    1. `pead.py`     — kazanc dosyalamalarini fiyat serisine eslerken
    2. `event_study.py` — 8-K olaylarini anormal getiri serisine eslerken
    3. `intraday_gap.py` — bosluklari 15dk seanslarina eslerken

  Her seferinde ayni naif kalip yazildi:

      idx = index.get(day)
      if idx is None:
          idx = index[min(d for d in index if d > day)]    # <- HATA

  Kalip masum gorunur ("islem gunu degilse sonrakini al") ama veri
  penceresinden ONCEKI her olayi serinin ILK gunune esler. Sonuc: binlerce
  olay birkac gune yigilir ve sahte bir etki uretilir.

  Olculen ornek: PEAD calismasinda 2012-2020 arasi dosyalamalar 2020
  Eylul'undeki birkac gune yigildi ve "+%2 surukleme" uretti. Imza
  belirgindi — 2012-2020 hep +%2.0, 2021 sonrasi negatif.

  Ayni hatayi ucuncu kez yazdiktan sonra dogru cozum belli: kalibi
  tekrar yazmak degil, TEK BIR YERDE dogru yazip her yerden cagirmak.

KURAL:
  Ileri bakis SINIRLIDIR. Tarih, pencerenin disindaysa olay ATLANIR —
  yaklastirilmaz.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import TypeVar

T = TypeVar("T")

DEFAULT_MAX_LOOKAHEAD_DAYS = 5
"""Hafta sonu (2 gun) + uzun tatil hafta sonu (3 gun) icin yeterli.
Daha buyuk bir deger, veri boslugunu 'sonraki seans' saymaya baslar."""


def session_index(
    index: dict[date, T],
    when: date,
    max_lookahead_days: int = DEFAULT_MAX_LOOKAHEAD_DAYS,
) -> T | None:
    """Bir tarihe karsilik gelen seans degeri.

    Args:
        index: tarih -> deger (indeks, konum, ne olursa).
        when: aranan tarih.
        max_lookahead_days: tarih islem gunu degilse en fazla bu kadar
            gun ileri bakilir.

    Returns:
        Eslesme varsa deger; tarih pencerenin disindaysa veya
        `max_lookahead_days` icinde islem gunu yoksa None.

    Ornekler:
        >>> idx = {date(2026, 3, 2): 10, date(2026, 3, 3): 11}
        >>> session_index(idx, date(2026, 3, 2))
        10
        >>> session_index(idx, date(2026, 2, 28))   # Cumartesi -> Pazartesi
        10
        >>> session_index(idx, date(2012, 5, 1)) is None   # pencere disi
        True
    """
    direct = index.get(when)
    if direct is not None:
        return direct
    for offset in range(1, max_lookahead_days + 1):
        candidate = index.get(when + timedelta(days=offset))
        if candidate is not None:
            return candidate
    return None


def next_session_after(
    sessions: set[date] | list[date] | dict[date, object],
    when: date,
    max_lookahead_days: int = DEFAULT_MAX_LOOKAHEAD_DAYS,
) -> date | None:
    """Verilen tarihten SONRAKI ilk seans gunu.

    `session_index`ten farki: tarihin kendisini DAHIL ETMEZ. Kapanis
    sonrasi olaylarda gerekli — dosyalama T gunu kapanistan sonra
    yapildiysa ilk islem firsati T+1'dir.

    Ileri bakis yine SINIRLIDIR: pencere disindaki bir tarih icin None
    doner, pencerenin ilk gunune eslemez.
    """
    available = set(sessions)
    for offset in range(1, max_lookahead_days + 1):
        candidate = when + timedelta(days=offset)
        if candidate in available:
            return candidate
    return None
