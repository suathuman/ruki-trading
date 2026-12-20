"""Mekan (venue) islem saatleri — borsa takviminden AYRI.

NEDEN AYRI BIR KAVRAM:
  Sistem `pandas_market_calendars` ile ABD borsa seansini biliyor
  (13:30-20:00 UTC). Ama emri gonderdigimiz yer borsa DEGIL, CFD
  saglayicisi ve onun saatleri farkli.

  Capital.com'un AAPL CFD'si icin bildirdigi takvim:
      Pzt 21:00-00:00, Sal-Per 08:00-00:00, Cum 08:00-21:00 (UTC)

  Pazartesi'ye dikkat: mekan 21:00'a kadar KAPALI, oysa ABD seansi
  13:30'da acilir. Yani her Pazartesi, borsa takvimimize gore "acik"
  olan tum saatlerde gonderilen emirler REDDEDILIR.

  Olculdu: "Rejected. AAPL is currently closed. Timetable in place..."

BU MODUL NE YAPAR:
  Brokerin bildirdigi `openingHours` sozlugunu ayristirir ve "su an
  emir gonderilebilir mi" sorusunu cevaplar. Borsa takvimi yerine
  gecmez — ONA EKLENIR. Iki kapi da acik olmalidir:

      borsa acik (veri/gosterge anlamli)  VE  mekan acik (emir kabul)

GECE YARISI SARKAN SEANSLAR:
  "tue: 08:00 - 00:00" Sali 08:00'den Carsamba 00:00'a kadar demektir.
  Bitis saati baslangictan kucuk ya da esitse seans ERTESI GUNE sarkar.
  Bunu yok saymak, aksam seansini tamamen kapali saymak olurdu.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, time, timedelta

log = logging.getLogger(__name__)

# Brokerin kullandigi gun kisaltmalari, Python'un weekday() sirasinda.
WEEKDAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


@dataclass(frozen=True)
class TradingWindow:
    """Bir gunun tek bir islem araligi."""

    weekday: int
    """0 = Pazartesi."""
    start: time
    end: time

    @property
    def spans_midnight(self) -> bool:
        """Seans ertesi gune sarkiyor mu?

        "08:00 - 00:00" gibi bir aralik, bitis saati baslangictan
        kucuk/esit oldugu icin ertesi gune sarkar.
        """
        return self.end <= self.start


@dataclass(frozen=True)
class VenueHours:
    """Bir enstrumanin mekan islem saatleri."""

    windows: tuple[TradingWindow, ...]
    zone: str = "UTC"

    @property
    def is_known(self) -> bool:
        return bool(self.windows)

    def is_open(self, when: datetime) -> bool:
        """`when` aninda mekan emir kabul ediyor mu?

        `when` UTC olmali (brokerin bildirdigi zone genelde UTC).
        Saat bilgisi YOKSA True doner — bilmedigimiz bir seyi
        "kapali" saymak, sistemi hic islem yapmaz hale getirirdi ve
        brokerin reddi zaten son sozdur.
        """
        if not self.windows:
            return True

        for window in self.windows:
            if self._covers(window, when):
                return True
        return False

    @staticmethod
    def _covers(window: TradingWindow, when: datetime) -> bool:
        moment = when.time()

        if not window.spans_midnight:
            return when.weekday() == window.weekday and window.start <= moment < window.end

        # Gece yarisini asan seans iki parcada kontrol edilir:
        #   1) baslangic gununde, start'tan gece yarisina kadar
        #   2) ERTESI gunde, gece yarisindan end'e kadar
        if when.weekday() == window.weekday and moment >= window.start:
            return True
        previous_day = (when.weekday() - 1) % 7
        if previous_day == window.weekday and window.end != time(0, 0):
            return moment < window.end
        return False

    def next_open(self, when: datetime, horizon_days: int = 8) -> datetime | None:
        """Bir sonraki acilis ani. Bulunamazsa None.

        Kullanicinin "neden islem yok" sorusunu cevaplamak icin: sistem
        beklerken NE KADAR bekleyecegini soyleyebilmeli.
        """
        if not self.windows:
            return None
        cursor = when
        for _ in range(horizon_days * 24 * 4):  # 15 dakikalik adimlar
            if self.is_open(cursor):
                return cursor
            cursor += timedelta(minutes=15)
        return None

    def describe(self) -> str:
        if not self.windows:
            return "saat bilgisi yok"
        names = ("Pzt", "Sal", "Car", "Per", "Cum", "Cmt", "Paz")
        by_day: dict[int, list[str]] = {}
        for window in self.windows:
            by_day.setdefault(window.weekday, []).append(
                f"{window.start.strftime('%H:%M')}-{window.end.strftime('%H:%M')}"
            )
        return "  ".join(
            f"{names[day]} {','.join(ranges)}"
            for day, ranges in sorted(by_day.items())
        )


def parse_opening_hours(payload: dict | None) -> VenueHours:
    """Brokerin `openingHours` sozlugunu ayristirir.

    Beklenen bicim:
        {"mon": ["21:00 - 00:00"], "tue": ["08:00 - 00:00"], ...,
         "zone": "UTC"}

    Bozuk veya eksik girdi BOS saat listesi uretir; o durumda
    `is_open` her zaman True doner ve karar brokere birakilir.
    """
    if not isinstance(payload, dict):
        return VenueHours(())

    windows: list[TradingWindow] = []
    for index, key in enumerate(WEEKDAY_KEYS):
        ranges = payload.get(key) or []
        if not isinstance(ranges, (list, tuple)):
            continue
        for raw in ranges:
            window = _parse_range(index, str(raw))
            if window is not None:
                windows.append(window)

    zone = str(payload.get("zone") or "UTC")
    return VenueHours(tuple(windows), zone)


def _parse_range(weekday: int, raw: str) -> TradingWindow | None:
    parts = [p.strip() for p in raw.replace("—", "-").split("-")]
    if len(parts) != 2:
        return None
    try:
        start = _parse_time(parts[0])
        end = _parse_time(parts[1])
    except ValueError:
        log.debug("islem saati ayristirilamadi: %r", raw)
        return None
    if start is None or end is None:
        return None
    return TradingWindow(weekday=weekday, start=start, end=end)


def _parse_time(raw: str) -> time | None:
    raw = raw.strip()
    if not raw:
        return None
    if raw in ("24:00", "00:00"):
        return time(0, 0)
    hour, _, minute = raw.partition(":")
    return time(int(hour), int(minute or 0))
