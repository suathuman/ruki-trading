"""Seans, tatil ve olay takvimi (Bolum 7.5, 11.4).

Blackout kurallarinin (Bolum 11.4) veri temeli burasi. Seans saatleri
`pandas_market_calendars` ile ET'de hesaplanir, disariya HER ZAMAN UTC
doner — cagiran taraf saat dilimi bilmek zorunda kalmaz.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache

import pandas as pd
import pandas_market_calendars as mcal

from src.utils.timeutils import UTC, ensure_utc, now_utc


@dataclass(frozen=True)
class Session:
    """Bir borsa seansi, UTC sinirlariyla."""

    day: date
    open_utc: datetime
    close_utc: datetime

    def contains(self, ts: datetime) -> bool:
        return self.open_utc <= ensure_utc(ts) < self.close_utc

    def minutes_from_open(self, ts: datetime) -> float:
        return (ensure_utc(ts) - self.open_utc).total_seconds() / 60

    def minutes_to_close(self, ts: datetime) -> float:
        return (self.close_utc - ensure_utc(ts)).total_seconds() / 60


@dataclass(frozen=True)
class CalendarEvent:
    """Kazanc aciklamasi veya makro veri yayini."""

    kind: str  # earnings | macro
    name: str
    at_utc: datetime
    ticker: str | None = None


class MarketCalendar:
    """NYSE seans takvimi + olay takvimi.

    Olay takvimi disaridan beslenir (kazanc tarihleri saglayicidan,
    makro tarihleri FRED/BLS'ten). Saglayici yoksa bos kalir ve blackout
    motoru sadece seans kurallarini uygular — sessizce yanlis calismaz.
    """

    def __init__(self, exchange: str = "NYSE") -> None:
        self.exchange = exchange
        self._cal = mcal.get_calendar(exchange)
        self._events: list[CalendarEvent] = []

    # ---------------- seanslar ----------------

    @lru_cache(maxsize=32)  # noqa: B019
    def _schedule(self, start: date, end: date) -> pd.DataFrame:
        return self._cal.schedule(start_date=start, end_date=end)

    def session_for(self, ts: datetime) -> Session | None:
        """Verilen ana denk gelen seans; borsa kapaliysa None."""
        ts = ensure_utc(ts)
        day = ts.astimezone(UTC).date()
        sched = self._schedule(day - timedelta(days=1), day + timedelta(days=1))
        for _, row in sched.iterrows():
            s = Session(
                day=row["market_open"].date(),
                open_utc=row["market_open"].to_pydatetime().astimezone(UTC),
                close_utc=row["market_close"].to_pydatetime().astimezone(UTC),
            )
            if s.contains(ts):
                return s
        return None

    def is_open(self, ts: datetime | None = None) -> bool:
        return self.session_for(ts or now_utc()) is not None

    def sessions_between(self, start: date, end: date) -> list[Session]:
        sched = self._schedule(start, end)
        return [
            Session(
                day=row["market_open"].date(),
                open_utc=row["market_open"].to_pydatetime().astimezone(UTC),
                close_utc=row["market_close"].to_pydatetime().astimezone(UTC),
            )
            for _, row in sched.iterrows()
        ]

    def next_session(self, after: datetime) -> Session | None:
        after = ensure_utc(after)
        d = after.date()
        for s in self.sessions_between(d, d + timedelta(days=10)):
            if s.open_utc > after:
                return s
        return None

    def trading_days(self, start: date, end: date) -> list[date]:
        return [s.day for s in self.sessions_between(start, end)]

    # ---------------- olaylar ----------------

    def add_event(self, event: CalendarEvent) -> None:
        self._events.append(event)

    def add_events(self, events: list[CalendarEvent]) -> None:
        self._events.extend(events)

    def clear_events(self) -> None:
        self._events.clear()

    @property
    def events(self) -> list[CalendarEvent]:
        return list(self._events)

    def earnings_for(self, ticker: str) -> list[CalendarEvent]:
        return [e for e in self._events if e.kind == "earnings" and e.ticker == ticker]

    def macro_events(self) -> list[CalendarEvent]:
        return [e for e in self._events if e.kind == "macro"]

    def events_within(
        self, ts: datetime, before: timedelta, after: timedelta, ticker: str | None = None
    ) -> list[CalendarEvent]:
        """`ts` etrafindaki pencerede yer alan olaylar.

        Pencere asimetriktir: makro olaylarda oncesi 30 dk, sonrasi 15 dk
        gibi (Bolum 11.4).
        """
        ts = ensure_utc(ts)
        out = []
        for e in self._events:
            if ticker is not None and e.ticker is not None and e.ticker != ticker:
                continue
            if (e.at_utc - before) <= ts <= (e.at_utc + after):
                out.append(e)
        return out


# Sık kullanilan tekil ornek; testler kendi ornegini kurabilir.
@lru_cache(maxsize=4)
def get_calendar(exchange: str = "NYSE") -> MarketCalendar:
    return MarketCalendar(exchange)
