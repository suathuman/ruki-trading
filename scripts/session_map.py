#!/usr/bin/env python
"""Seans haritasi — sistem bugun/yarin ne zaman islem yapabilir?

"Acilis ve kapanis saatlerini kacirmasin" sorusunun dogrulanabilir
cevabi. Uc kapinin hepsini yan yana gosterir:

    borsa takvimi   -> gostergeler anlamli mi
    mekan saatleri  -> broker emri kabul eder mi
    seans karartma  -> ilk/son dakikalar disinda miyiz

Ucu birden acik olmadan pozisyon acilmaz.

Kullanim:
    ruki session_map
    ruki session_map --date 2026-09-08
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from src.utils.timeutils import DISPLAY_TZ  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Seans haritasi")
    parser.add_argument("--date", help="YYYY-MM-DD (varsayilan: bugun)")
    parser.add_argument("--days", type=int, default=1)
    parser.add_argument("--symbol", default="AAPL")
    args = parser.parse_args()

    from src.config.loader import load_config
    from src.data.calendar import MarketCalendar
    from src.execution.venue_hours import parse_opening_hours
    from src.risk.blackout import BlackoutChecker

    config = load_config(cli_env="demo", env={"RUKI_ENV": "demo"})
    calendar = MarketCalendar()
    blackout = BlackoutChecker(config.blackouts, calendar)

    venue = _venue_hours(args.symbol)

    start = date.fromisoformat(args.date) if args.date else date.today()

    print("=" * 76)
    print(f"SEANS HARITASI — {args.symbol}")
    print("=" * 76)
    print()
    print(f"  Borsa karartmasi: ilk {config.blackouts.session_open_minutes} dk, "
          f"son {config.blackouts.session_close_minutes} dk")
    if venue is not None:
        print(f"  Mekan saatleri  : {venue.describe()}")
    else:
        print("  Mekan saatleri  : bilinmiyor (brokere baglanilamadi)")
    print()

    for offset in range(args.days):
        day = start + timedelta(days=offset)
        _render_day(day, calendar, blackout, venue, args.symbol)
    print("=" * 76)
    return 0


def _venue_hours(symbol: str):  # noqa: ANN202
    """Brokerden gercek mekan saatleri; alinamazsa None."""
    import os

    try:
        from src.config.schema import Environment
        from src.execution.capital_com import CapitalComBroker

        broker = CapitalComBroker(
            environment=Environment.DEMO,
            api_key=os.environ.get("CAPITAL_API_KEY", ""),
            identifier=os.environ.get("CAPITAL_IDENTIFIER", ""),
            password=os.environ.get("CAPITAL_PASSWORD", ""),
        )
        broker.connect()
        info = broker.find_instrument(symbol)
        broker.disconnect()
        return getattr(info, "opening_hours", None) if info else None
    except Exception:  # noqa: BLE001
        return None


def _render_day(day: date, calendar, blackout, venue, symbol: str) -> None:  # noqa: ANN001
    names = ("Pazartesi", "Sali", "Carsamba", "Persembe", "Cuma", "Cumartesi", "Pazar")
    print("-" * 76)
    print(f"  {day.isoformat()}  {names[day.weekday()]}")

    # NOT: `session_for(gece yarisi)` KULLANILMAZ.
    # Seans nesnesi yalnizca seans ICINDEKI bir an icin doner; gece
    # yarisiyla sormak her gunu "kapali" gosteriyordu. Gunu dakika
    # dakika taramak hem dogru hem de tatilleri kendiliginden yakalar.
    windows: list[tuple[datetime, datetime]] = []
    current_start: datetime | None = None

    base = datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)
    for minute in range(0, 24 * 60):
        moment = base + timedelta(minutes=minute)
        exchange_open = calendar.is_open(moment)
        venue_open = venue.is_open(moment) if venue is not None else True
        blocked = bool(blackout.check(ticker=symbol, ts=moment)) if exchange_open else True
        tradeable = exchange_open and venue_open and not blocked

        if tradeable and current_start is None:
            current_start = moment
        elif not tradeable and current_start is not None:
            windows.append((current_start, moment))
            current_start = None
    if current_start is not None:
        windows.append((current_start, base + timedelta(days=1)))

    if not windows:
        exchange_ever_open = any(
            calendar.is_open(base + timedelta(minutes=m)) for m in range(0, 24 * 60, 15)
        )
        if not exchange_ever_open:
            print("    Borsa KAPALI (hafta sonu veya TATIL) — islem yok")
        else:
            print("    ISLEM PENCERESI YOK (borsa acik ama mekan kapali)")
        if venue is not None:
            following = venue.next_open(base)
            if following:
                local = following.astimezone(DISPLAY_TZ)
                print(f"    Mekan sonraki acilis: {local:%d.%m %H:%M} (yerel)")
        print()
        return

    print("    ISLEM PENCERELERI:")
    total = 0
    for begin, end in windows:
        minutes = int((end - begin).total_seconds() // 60)
        total += minutes
        print(
            f"      {begin:%H:%M} - {end:%H:%M} UTC   "
            f"({begin.astimezone(DISPLAY_TZ):%H:%M} - "
            f"{end.astimezone(DISPLAY_TZ):%H:%M} yerel)   {minutes} dk"
        )
    print(f"    Toplam: {total} dakika")
    print()


if __name__ == "__main__":
    raise SystemExit(main())
