#!/usr/bin/env python
"""Bosluk calismasi — GERCEKTEN islenebilir pencerenin olculmesi.

Yapisal gercek: 8-K dosyalamalari kapanis sonrasi yapilir. "Olay gunu
hareketi" aslinda gece boslugudur ve islem yapilamaz. Ruki'nin girebilecegi
ilk pencere T+1 acilisidir.

Kullanim:
    ruki run_gap_study
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.analysis.gap_study import (  # noqa: E402
    GapStudyResult,
    build_gap_events,
    filing_time_distribution,
    render_timing,
    build_placebo_gaps,
    compare,
    filter_events,
)
from src.data.historical import load_candles  # noqa: E402
from src.db.session import get_engine, session_scope  # noqa: E402
from scripts.run_event_study import load_calendar  # noqa: E402

log = logging.getLogger("gap_study")


def main() -> int:
    parser = argparse.ArgumentParser(description="Ruki bosluk calismasi")
    parser.add_argument("--max-symbols", type=int, default=250)
    parser.add_argument("--min-gap", type=float, default=0.02, help="minimum |bosluk|")
    parser.add_argument("--min-volume", type=float, default=1.5)
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING, format="%(levelname)-7s %(message)s")

    get_engine()
    with session_scope() as session:
        from sqlalchemy import distinct, select

        from src.db.models import Candle

        calendar = load_calendar(session)
        tickers = [
            r[0] for r in session.execute(
                select(distinct(Candle.ticker)).where(Candle.timeframe == "1d")
            )
        ][: args.max_symbols]
        data = {}
        for ticker in tickers:
            if ticker == "SPY":
                continue
            frame = load_candles(session, ticker, "1d")
            if len(frame) > 60:
                data[ticker] = frame

    print("═" * 78)
    print("BOSLUK CALISMASI — gercekten islenebilir pencere")
    print("═" * 78)
    print("  YAPISAL GERCEK: 8-K'lar kapanis sonrasi dosyalanir (20:00-20:20 UTC).")
    print("  'Olay gunu hareketi' = gece boslugu = ISLEM YAPILAMAZ.")
    print("  Ruki'nin girebilecegi ilk an: T+1 ACILISI.")
    print()

    print(render_timing(filing_time_distribution(calendar)))
    print()

    events = build_gap_events(calendar, data)
    # Plasebo ornegi BUYUK tutulur: kosullu alt kumelerde (bosluk >%2 +
    # hacim) plasebo hizla erir ve karsilastirma gurultuye bogulur.
    placebo = build_placebo_gaps(data, n_per_symbol=400)
    print(f"  Kapanis sonrasi dosyalama: {len(events):,}  |  plasebo bosluk: {len(placebo):,}")
    print()

    scenarios = [
        ("TUM kapanis-sonrasi 8-K", {}, {}),
        (f"bosluk >%{args.min_gap * 100:.0f}",
         {"min_abs_gap": args.min_gap}, {"min_abs_gap": args.min_gap}),
        (f"bosluk >%{args.min_gap * 100:.0f} + hacim >{args.min_volume:.1f}x",
         {"min_abs_gap": args.min_gap, "min_volume_ratio": args.min_volume},
         {"min_abs_gap": args.min_gap, "min_volume_ratio": args.min_volume}),
        ("KAZANC + bosluk >%2",
         {"min_abs_gap": 0.02, "earnings_only": True}, {"min_abs_gap": 0.02}),
        ("YUKARI bosluk >%2",
         {"min_abs_gap": 0.02, "gap_direction": 1}, {"min_abs_gap": 0.02, "gap_direction": 1}),
        ("ASAGI bosluk >%2",
         {"min_abs_gap": 0.02, "gap_direction": -1}, {"min_abs_gap": 0.02, "gap_direction": -1}),
    ]

    findings = []
    for label, ev_filters, pl_filters in scenarios:
        ev = GapStudyResult(label, filter_events(events, **ev_filters))
        pl = GapStudyResult(f"{label} [plasebo]", filter_events(placebo, **pl_filters))
        if ev.n < 30:
            print(f"{label}: n={ev.n} — ornek yetersiz")
            print()
            continue
        print(ev.render())
        for horizon, name in (("intraday", "T+1 gun ici"), ("day5", "T+1..T+5")):
            line = compare(ev, pl, horizon)
            print(f"  [{name}] {line}")
            if "ISLENEBILIR OLAY ETKISI" in line:
                findings.append((label, name, line))
        print()

    print("═" * 78)
    if findings:
        print("  PLASEBOYU POZITIF YONDE GECEN BULGULAR:")
        for label, name, line in findings:
            print(f"    {label} / {name}")
            print(f"      {line.strip()}")
        print()
        print("  NOT: bu tek basina strateji demek DEGIL. Sirasiyla maliyet filtresi")
        print("  (edge >= 3x maliyet), coklu test duzeltmesi ve out-of-sample")
        print("  dogrulamasi gerekir (Bolum 16.2).")
    else:
        print("  Hicbir senaryo plaseboyu POZITIF yonde gecmedi.")
        print("  -> Kapanis sonrasi 8-K bosluklarinda islenebilir bir devam yok.")
        print()
        print("  Bu, piyasanin 8-K haberini ACILIS BOSLUGUNDA tam fiyatladigi")
        print("  anlamina gelir — Bolum 2.1'in umut ettigi verimsizlik, gunluk")
        print("  cozunurlukte bu evrende bulunmuyor.")
    print("═" * 78)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
