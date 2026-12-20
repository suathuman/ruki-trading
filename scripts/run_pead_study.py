#!/usr/bin/env python
"""PEAD testi — kazanc SURPRIZINE kosullu surukleme.

Onceki olay calismasi "8-K var mi" diye sordu ve bir sey bulamadi. Ama
PEAD literaturu suruklemenin SURPRIZ BUYUKLUGUNE kosullu oldugunu
soyluyor — yani onceki test olgunun kosullandigi degiskeni hic olcmedi.

Kullanim:
    ruki run_pead_study
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.analysis.pead import run_pead_study  # noqa: E402
from src.data.fundamentals import EarningsSurprise  # noqa: E402
from src.data.historical import load_candles  # noqa: E402
from src.db.session import get_engine, session_scope  # noqa: E402

log = logging.getLogger("pead")
SURPRISES = Path(__file__).resolve().parents[1] / "data" / "earnings_surprises.json"


# Yukleyici KUTUPHANEYE tasindi (src/data/fundamentals.py) ki hem
# backtest hem orkestrator ayni koddan okusun. Onceden burada
# oldugu icin orkestrator yukleyemiyordu ve earnings_drift canlida
# hic sinyal uretmiyordu.
from src.data.fundamentals import load_surprises  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Ruki PEAD testi")
    parser.add_argument("--benchmark", default="SPY")
    parser.add_argument("--deciles", type=int, default=10)
    parser.add_argument("--surprises", type=Path, default=SURPRISES)
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING, format="%(levelname)-7s %(message)s")

    surprises = load_surprises(args.surprises)

    get_engine()
    with session_scope() as session:
        from sqlalchemy import distinct, select

        from src.db.models import Candle

        tickers = [
            r[0] for r in session.execute(
                select(distinct(Candle.ticker)).where(Candle.timeframe == "1d")
            )
        ]
        data = {}
        for ticker in tickers:
            if ticker == args.benchmark:
                continue
            frame = load_candles(session, ticker, "1d")
            if len(frame) > 260:
                data[ticker] = frame
        benchmark = load_candles(session, args.benchmark, "1d")

    print("═" * 96)
    print("PEAD TESTI — kazanc surprizine kosullu surukleme")
    print("═" * 96)
    print(f"  Surpriz kaydi : {len(surprises):,}  (SEC XBRL, mevsimsel rastgele yuruyus)")
    print(f"  Fiyat verisi  : {len(data)} sembol")
    print(f"  Benchmark     : {args.benchmark}")
    print()

    result = run_pead_study(surprises, data, benchmark, n_deciles=args.deciles)
    print(result.render())
    print()
    print("═" * 96)

    ls20 = result.long_short("car_20")
    rho, p = result.monotonicity()
    if abs(ls20["t"]) > 2.0 and rho > 0.6 and p < 0.05:
        print("  PEAD BULGUSU: long-short anlamli VE onlukler monoton.")
        print("  -> Bir sonraki adim: maliyet filtresi (edge >= 3x maliyet),")
        print("     coklu test duzeltmesi, out-of-sample dogrulama (Bolum 16.2).")
    elif abs(ls20["t"]) > 2.0:
        print("  Long-short anlamli ama onlukler MONOTON DEGIL.")
        print("  -> Tek bir onlugun sansi olabilir; monotonluk olmadan olgu sayilmaz.")
    else:
        print("  PEAD bulunamadi: long-short farki istatistiksel olarak anlamsiz.")
        print("  -> Bu evren, bu donem ve bu surpriz vekiliyle olgu yok.")
    print("═" * 96)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
