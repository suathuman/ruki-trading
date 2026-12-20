#!/usr/bin/env python
"""Bosluk sonrasi GUN ICI sekil — suruklemenin nerede oldugu.

Gunluk mum "acilis -> kapanis" toplamini verir; bu betik o toplamin
NEREDE olustugunu gosterir. Strateji tasarimini belirleyen sey budur.

Kullanim:
    ruki run_intraday_gap
    ruki run_intraday_gap --min-gap 0.02
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.analysis.intraday_gap import (  # noqa: E402
    IntradayGapResult,
    build_intraday_events,
    build_placebo_intraday,
    compare,
)
from src.data.historical import load_candles  # noqa: E402
from src.db.session import get_engine, session_scope  # noqa: E402
from scripts.run_event_study import load_calendar  # noqa: E402

log = logging.getLogger("intraday_gap")


def main() -> int:
    parser = argparse.ArgumentParser(description="Ruki gun ici bosluk analizi")
    parser.add_argument("--min-gap", type=float, default=0.0)
    parser.add_argument("--earnings-only", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING, format="%(levelname)-7s %(message)s")

    get_engine()
    with session_scope() as session:
        from sqlalchemy import distinct, select

        from src.db.models import Candle

        calendar = load_calendar(session)
        tickers = [
            r[0] for r in session.execute(
                select(distinct(Candle.ticker)).where(Candle.timeframe == "15m")
            )
        ]
        intraday, daily = {}, {}
        for ticker in tickers:
            bars = load_candles(session, ticker, "15m")
            frame = load_candles(session, ticker, "1d")
            if len(bars) > 100 and len(frame) > 30:
                intraday[ticker] = bars
                daily[ticker] = frame

    if not intraday:
        log.error("15dk veri yok — once scripts/accumulate_intraday.py calistirin")
        return 1

    span = min(b["ts"].min() for b in intraday.values()), max(b["ts"].max() for b in intraday.values())
    print("═" * 74)
    print("GUN ICI BOSLUK ANALIZI — suruklemenin NEREDE oldugu")
    print("═" * 74)
    print(f"  intraday pencere: {span[0].date()} -> {span[1].date()}, {len(intraday)} sembol")
    print("  Kumulatif egri 'ne kadar', MARJINAL egri 'nerede' sorusunu cevaplar.")
    print()

    filter_fn = (lambda f: f.is_earnings) if args.earnings_only else None
    label = "KAZANC" if args.earnings_only else "TUM 8-K"

    events = build_intraday_events(
        calendar, intraday, daily, filter_fn=filter_fn, min_abs_gap=args.min_gap
    )
    placebo = build_placebo_intraday(intraday, daily, min_abs_gap=args.min_gap)

    result = IntradayGapResult(f"{label} kapanis-sonrasi bosluklari", events)
    placebo_result = IntradayGapResult("PLASEBO (olay yok)", placebo)

    if result.n < 30:
        print(f"  {label}: n={result.n} — ornek yetersiz (minimum 30).")
        print()
        print("  Ucretsiz intraday gecmis KAYAN penceredir (~60 gun). Orneklem")
        print("  ancak birikimle buyur: scripts/accumulate_intraday.py her")
        print("  islem gunu calismali.")
        return 0

    print(result.render())
    print()
    print(placebo_result.render())
    print()
    print("═" * 74)
    print("PLASEBOYA KARSI (bosluk yonunde kumulatif devam)")
    print("═" * 74)
    for minutes in result.checkpoints:
        print(compare(result, placebo_result, minutes))
    print()
    print("  NOT: orneklem kucuk ve intraday pencere ~60 gun. Bu bir ILK")
    print("  BAKISTIR, karar degil. Birikim surdukce guvenilirlik artar.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
