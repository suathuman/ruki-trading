#!/usr/bin/env python
"""Olay calismasi — Bolum 2.1'in "ikinci dalga" tezini sinar.

Soru: haber sokundan SONRA istatistiksel olarak anlamli bir surukleme
var mi? Yoksa news_reaction stratejisi yazmanin anlami yok.

Kullanim:
    ruki run_event_study
    ruki run_event_study --by-item
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.analysis.event_study import (  # noqa: E402
    compare_to_placebo,
    conditional_study,
    run_event_study,
    run_placebo_study,
    study_by_item,
)
from src.data.historical import load_candles  # noqa: E402
from src.data.news.edgar_historical import EventCalendar, Filing  # noqa: E402
from src.db.session import get_engine, session_scope  # noqa: E402

log = logging.getLogger("event_study")


def load_calendar(session, since: date | None = None) -> EventCalendar:  # noqa: ANN001
    """DB'deki EDGAR dosyalamalarindan olay takvimi kurar."""
    from src.db.models import NewsItem

    query = session.query(NewsItem).filter(NewsItem.source == "edgar")
    if since:
        from src.utils.timeutils import UTC
        from datetime import datetime

        query = query.filter(NewsItem.published_at >= datetime(since.year, since.month, since.day, tzinfo=UTC))

    calendar = EventCalendar()
    for row in query.all():
        tickers = row.tickers or []
        rationale = row.score_rationale or {}
        for ticker in tickers:
            calendar.add(
                Filing(
                    ticker=ticker,
                    cik="",
                    form=row.form_type or "8-K",
                    filing_date=row.published_at.date(),
                    accession=row.external_id,
                    items=tuple(rationale.get("items", [])),
                    # SAAT BILGISI SART: 8-K'larin cogu kapanis sonrasi
                    # dosyalanir ve bosluk calismasi (gap_study) bu ayrima
                    # dayanir. Yalnizca tarihi tasimak, tum dosyalamalari
                    # gece yarisina koyar ve "kapanis sonrasi" filtresi
                    # hicbir seyi gecirmez.
                    acceptance_datetime=row.published_at,
                )
            )
    return calendar


def main() -> int:
    parser = argparse.ArgumentParser(description="Ruki olay calismasi")
    parser.add_argument("--benchmark", default="SPY")
    parser.add_argument("--by-item", action="store_true", help="her 8-K item kodu ayri")
    parser.add_argument("--min-events", type=int, default=30)
    parser.add_argument("--max-symbols", type=int, default=250)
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
            if ticker == args.benchmark:
                continue
            frame = load_candles(session, ticker, "1d")
            if len(frame) > 260:
                data[ticker] = frame
        benchmark = load_candles(session, args.benchmark, "1d")

    if benchmark.empty:
        log.error("benchmark verisi yok: %s", args.benchmark)
        return 1

    stats = calendar.stats()
    print("═" * 74)
    print("OLAY CALISMASI — Bolum 2.1 'ikinci dalga' tezinin sinanmasi")
    print("═" * 74)
    print(f"  Olay takvimi : {stats['dosyalama']:,} dosyalama, {stats['semboller']} sembol, "
          f"{stats['kazanc_olayi']:,} kazanc olayi")
    print(f"  Fiyat verisi : {len(data)} sembol")
    print(f"  Benchmark    : {args.benchmark} (beta duzeltmesi icin)")
    print()
    print("  Anormal getiri = sembol getirisi - beta x endeks getirisi")
    print("  'Yon-duzeltilmis surukleme' = olay gunu yonune gore t+1..t+5")
    print("─" * 74)
    print()

    overall = run_event_study(calendar, data, benchmark, label="TUM 8-K OLAYLARI")
    print(overall.render())
    print()

    earnings = run_event_study(
        calendar, data, benchmark,
        filter_fn=lambda f: f.is_earnings,
        label="KAZANC ACIKLAMALARI (item 2.02)",
    )
    print(earnings.render())
    print()

    non_earnings = run_event_study(
        calendar, data, benchmark,
        filter_fn=lambda f: not f.is_earnings and f.item_codes,
        label="KAZANC DISI 8-K OLAYLARI",
    )
    print(non_earnings.render())
    print()

    # --- PLASEBO KONTROLU (Bolum 15.2 survivorship tuzagi) ---
    print("═" * 74)
    print("PLASEBO KONTROLU — olay OLMAYAN rastgele gunler")
    print("═" * 74)
    print("  Evren bugunun buyuk kapitalizasyonlu hisseleri; gecmise bakildiginda")
    print("  yapisal bir pozitif surukleme icerir (survivorship). Olay etkisi ancak")
    print("  bu tabandan ARTA KALAN kisimdir.")
    print()
    placebo = run_placebo_study(data, benchmark)
    print(placebo.render())
    print()
    for study in (overall, earnings, non_earnings):
        print(f"{study.label}:")
        print(compare_to_placebo(study, placebo, days=20))
        print()

    # --- ADIL TEST: news_reaction'in GERCEK giris kosulu ---
    print("═" * 74)
    print("ADIL TEST — news_reaction'in gercek giris kosuluyla (Bolum 9.2/4)")
    print("═" * 74)
    print("  Strateji 'herhangi bir 8-K'ya girmez; haber + HACIM PATLAMASI +")
    print("  FIYAT TEYIDI arar. Yalnizca o olaylar test edilir.")
    print()
    placebo_cond = conditional_study(placebo, 0.02, 2.0, label_suffix=" [PLASEBO]")
    for base in (overall, earnings):
        for move, vol in ((0.02, 2.0), (0.04, 3.0)):
            cond = conditional_study(base, move, vol)
            if cond.n < 30:
                print(f"{cond.label}: n={cond.n} — ornek yetersiz")
                print()
                continue
            print(cond.render())
            sd = cond.signed_drift_stats(5)
            print(f"  -> yon-duzeltilmis 5g: %{sd['mean'] * 100:+.3f}  t={sd['t_stat']:+.2f}  n={sd['n']}")
            print()
    if placebo_cond.n >= 30:
        print("PLASEBO, ayni kosulla (buyuk hareket + hacim, ama OLAY YOK):")
        sd = placebo_cond.signed_drift_stats(5)
        print(f"  yon-duzeltilmis 5g: %{sd['mean'] * 100:+.3f}  t={sd['t_stat']:+.2f}  n={sd['n']}")
        print()

    if args.by_item:
        print("═" * 74)
        print("ITEM KODUNA GORE (|t| buyukten kucuge)")
        print("═" * 74)
        for study in study_by_item(calendar, data, benchmark, args.min_events):
            print(study.render())
            print()

    print("═" * 74)
    survivors = [s for s in (overall, earnings, non_earnings) if s.has_drift]
    if survivors:
        print("  ANLAMLI IKINCI DALGA BULUNAN GRUPLAR:")
        for s in survivors:
            st = s.signed_drift_stats(5)
            print(f"    {s.label}: %{st['mean'] * 100:+.3f} / 5 gun, t={st['t_stat']:+.2f}, n={st['n']}")
        print()
        print("  -> news_reaction stratejisi bu pencereye gore tasarlanabilir.")
        print("     NOT: t-istatistigi tek basina yeterli DEGIL; coklu test")
        print("     duzeltmesi ve maliyet sonrasi edge ayrica olculmeli.")
    else:
        print("  Hicbir grupta istatistiksel olarak anlamli ikinci dalga yok.")
        print("  -> Bu evren ve zaman diliminde news_reaction icin olgu bulunamadi.")
    print("═" * 74)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
