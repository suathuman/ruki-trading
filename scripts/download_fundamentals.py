#!/usr/bin/env python
"""SEC XBRL ceyreklik EPS + kazanc surprizi (SUE) indirir.

Bernard & Thomas (1989) mevsimsel rastgele yuruyus modeli — analist
tahmini GEREKMEZ, tamamen ucretsiz.

Kullanim:
    ruki download_fundamentals
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from src.data.fundamentals import SecFundamentals, SurpriseBook, compute_surprises  # noqa: E402
from src.data.news.edgar_historical import EdgarHistorical  # noqa: E402
from src.data.universe import Universe  # noqa: E402

log = logging.getLogger("fundamentals")
OUTPUT = Path(__file__).resolve().parents[1] / "data" / "earnings_surprises.json"


def main() -> int:
    parser = argparse.ArgumentParser(description="Ruki kazanc surprizi indirici")
    parser.add_argument("--tickers", help="virgullu; verilmezse point-in-time evren")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    if args.tickers:
        tickers = [t.strip().upper() for t in args.tickers.split(",")]
    else:
        try:
            tickers = Universe.from_index_history().tickers
        except FileNotFoundError:
            tickers = Universe.from_yaml().tickers
    if args.limit:
        tickers = tickers[: args.limit]

    fundamentals = SecFundamentals()
    cik_map = EdgarHistorical().ticker_to_cik()
    book = SurpriseBook()

    ok = skipped = 0
    for i, ticker in enumerate(tickers, 1):
        cik = cik_map.get(ticker) or cik_map.get(ticker.replace("-", "."))
        if cik is None:
            skipped += 1
            continue
        try:
            records = fundamentals.quarterly_eps(ticker, cik)
            surprises = compute_surprises(records)
        except Exception as exc:  # noqa: BLE001
            log.warning("%s basarisiz: %s", ticker, exc)
            continue
        if not surprises:
            skipped += 1
            continue
        book.add_many(surprises)
        ok += 1
        if i % 25 == 0:
            log.info("[%d/%d] %s: %d surpriz (toplam %d)",
                     i, len(tickers), ticker, len(surprises), len(book.all))

    stats = book.stats()
    log.info("bitti: %d sembol, %d surpriz, %d atlandi", ok, stats["surprizler"], skipped)
    log.info("medyan SUE %.3f, pozitif oran %.1f%%",
             stats["medyan_sue"], stats["pozitif_oran"] * 100)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({
        "kaynak": "SEC XBRL companyconcept (EarningsPerShare*)",
        "model": "mevsimsel rastgele yuruyus (Bernard & Thomas 1989)",
        "surprizler": [
            {
                "ticker": s.ticker, "period_end": str(s.period_end), "filed": str(s.filed),
                "eps": s.eps, "eps_year_ago": s.eps_year_ago,
                "surprise": s.surprise, "sue": s.sue,
            }
            for s in book.all
        ],
    }), encoding="utf-8")
    log.info("kaydedildi: %s", args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
