#!/usr/bin/env python
"""Tarihsel veri indirme (Bolum 25/4).

Anahtarsiz calisir: yfinance birincil kaynaktir. Alpaca anahtarlari
tanimliysa SIP verisi oncelik alir ve `end >= simdi - 15dk` kurali
otomatik uygulanir.

Kullanim:
    ruki download_history --years 3
    ruki download_history --tickers AAPL,MSFT --timeframe 1d
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.data.historical import fetch_candles, store_candles  # noqa: E402
from src.data.quality import check_candles  # noqa: E402
from src.data.universe import Universe  # noqa: E402
from src.db.session import create_all, get_engine, session_scope  # noqa: E402
from src.utils.timeutils import now_utc  # noqa: E402

log = logging.getLogger("download_history")


def main() -> int:
    parser = argparse.ArgumentParser(description="Ruki tarihsel veri indirici")
    parser.add_argument("--tickers", help="virgullu liste; verilmezse universe.yaml")
    parser.add_argument("--timeframe", default="1d", choices=["1d", "1h", "15m", "5m", "1m"])
    parser.add_argument("--years", type=float, default=3.0)
    parser.add_argument("--source", default="auto", choices=["auto", "yfinance", "alpaca"])
    parser.add_argument("--limit", type=int, help="ilk N sembolle sinirla")
    parser.add_argument("--sleep", type=float, default=0.3, help="istekler arasi bekleme (sn)")
    parser.add_argument("--db-url", help="alternatif veritabani URL'i")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
    )

    universe = Universe.from_yaml()
    tickers = (
        [t.strip().upper() for t in args.tickers.split(",")]
        if args.tickers
        else universe.tickers + universe.benchmarks
    )
    if args.limit:
        tickers = tickers[: args.limit]

    engine = get_engine(args.db_url) if args.db_url else get_engine()
    create_all(engine)

    end = now_utc()
    start = end - timedelta(days=int(args.years * 365.25))
    log.info(
        "%d sembol, %s, %s -> %s (kaynak: %s)",
        len(tickers), args.timeframe, start.date(), end.date(), args.source,
    )

    ok = failed = 0
    total_rows = 0
    with session_scope() as session:
        for i, ticker in enumerate(tickers, 1):
            try:
                result = fetch_candles(ticker, args.timeframe, start, end, prefer=args.source)
                if result.frame.empty:
                    log.warning("[%d/%d] %s: veri yok", i, len(tickers), ticker)
                    failed += 1
                    continue
                report = check_candles(result.frame, ticker, args.timeframe)
                rows = store_candles(session, result)
                total_rows += rows
                ok += 1
                log.info(
                    "[%d/%d] %s: %d mum (%s) — %s",
                    i, len(tickers), ticker, rows, result.source, report,
                )
                if i % 25 == 0:
                    session.commit()
            except Exception as exc:  # noqa: BLE001
                log.error("[%d/%d] %s basarisiz: %s", i, len(tickers), ticker, exc)
                failed += 1
            time.sleep(args.sleep)

    log.info("bitti: %d basarili, %d basarisiz, %d satir", ok, failed, total_rows)
    return 0 if ok > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
