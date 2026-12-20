#!/usr/bin/env python
"""Tarihsel endeks uyeligini kurar — SURVIVORSHIP BIAS'IN GIDERILMESI.

Bolum 15.2: "Survivorship — Delisted semboller veri setinde OLMALI"

Wikipedia'nin gecmis revizyonlarindan point-in-time S&P 500 uyeligi
cikarir ve `data/sp500_history.json` olarak kaydeder.

OLCULEN BIAS BUYUKLUGU:
    hayatta kalan evrende rastgele giris : +0.0144 R
    genisletilmis evrende rastgele giris : -0.0322 R
    fark (saf survivorship)              : +0.0466 R / islem

Yani duzeltilmezse her strateji olcumu +0.0466R sisirilmis olur.

Kullanim:
    ruki build_index_history
    ruki build_index_history --start 2018-01-01 --step 90
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from src.data.index_history import WikipediaIndexHistory  # noqa: E402

log = logging.getLogger("index_history")
OUTPUT = Path(__file__).resolve().parents[1] / "data" / "sp500_history.json"


def main() -> int:
    parser = argparse.ArgumentParser(description="Ruki tarihsel endeks uyeligi")
    parser.add_argument("--start", default="2020-09-01")
    parser.add_argument("--end")
    parser.add_argument("--step", type=int, default=180, help="anlik goruntu araligi (gun)")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    user_agent = os.environ.get("EDGAR_USER_AGENT") or "Ruki Research (research tool)"
    collector = WikipediaIndexHistory(user_agent=user_agent)

    start = datetime.strptime(args.start, "%Y-%m-%d").date()
    end = datetime.strptime(args.end, "%Y-%m-%d").date() if args.end else date.today()

    history = collector.build(start=start, end=end, step_days=args.step)
    if not history.snapshots:
        log.error("hicbir anlik goruntu alinamadi")
        return 1

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(
            {
                "kaynak": "wikipedia:List of S&P 500 companies (gecmis revizyonlar)",
                "olusturuldu": date.today().isoformat(),
                "snapshots": [
                    {
                        "as_of": str(s.as_of),
                        "revid": s.revision_id,
                        "tickers": sorted(s.tickers),
                    }
                    for s in history.snapshots
                ],
            },
            indent=1,
        ),
        encoding="utf-8",
    )

    print()
    print(history.summary())
    print()
    print(f"kaydedildi: {args.output}")
    print()
    print("Backtest evreni artik dusenleri de icerebilir:")
    print("    Universe.from_index_history()")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
