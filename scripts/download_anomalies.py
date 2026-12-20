#!/usr/bin/env python
"""SEC XBRL'den muhasebe anomalisi verisi indirir.

Dort anomali (hepsi hakemli literaturden, hepsi ucretsiz veriyle):
  tahakkuklar (Sloan 1996), varlik buyumesi (Cooper ve dig. 2008),
  net hisse ihraci (Pontiff & Woodgate 2008), brut karlilik
  (Novy-Marx 2013).

AMAC: earnings_drift ile BAGIMSIZ sinyal aramak. Bagimsizlik farkli
veri kaynagi ve farkli mekanizma ister; bu dordu bilancodan gelir ve
degerleme anomalisidir, PEAD ise fiyat tepkisidir.

Kullanim:
    ruki download_anomalies
    ruki download_anomalies --limit 20   # hizli deneme
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from src.analysis.anomalies import compute_all  # noqa: E402
from src.data.news.edgar_historical import EdgarHistorical  # noqa: E402
from src.data.universe import Universe  # noqa: E402
from src.data.xbrl_facts import XbrlFacts  # noqa: E402

log = logging.getLogger("anomalies")
OUTPUT = Path(__file__).resolve().parents[1] / "data" / "anomaly_values.json"


def main() -> int:
    parser = argparse.ArgumentParser(description="Muhasebe anomalisi verisi indir")
    parser.add_argument("--limit", type=int, help="yalnizca ilk N sembol")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    universe = Universe.from_yaml()
    tickers = universe.tickers
    if args.limit:
        tickers = tickers[: args.limit]

    log.info("%d sembol icin XBRL cekiliyor...", len(tickers))
    edgar = EdgarHistorical()
    cik_map = edgar.ticker_to_cik()
    facts_client = XbrlFacts()

    rows: list[dict] = []
    missing_cik = 0
    no_data = 0

    for i, ticker in enumerate(tickers, 1):
        cik = cik_map.get(ticker.upper())
        if not cik:
            missing_cik += 1
            continue

        try:
            book = facts_client.fetch(ticker, cik)
        except Exception as exc:  # noqa: BLE001
            log.warning("%s cekilemedi: %s", ticker, exc)
            continue

        # Her mali donem icin ayri bir gozlem uret. `before` olarak o
        # donemin SUNULMA tarihini kullaniriz; boylece her gozlem
        # yalnizca o an bilinen veriyle hesaplanir.
        filing_dates = sorted({
            f.filed for facts in book.instants.values() for f in facts
        } | {
            f.filed for facts in book.periods.values() for f in facts
        })

        produced = 0
        for filed in filing_dates:
            values = compute_all(book, before=filed)
            for name, value in values.items():
                # Yalnizca bu sunumla YENI gelen degerleri al; ayni
                # deger sonraki sunumlarda tekrar gorunur.
                if value.known_at != filed:
                    continue
                rows.append({
                    "ticker": value.ticker, "name": name,
                    "value": round(value.value, 6),
                    "as_of": value.as_of.isoformat(),
                    "known_at": value.known_at.isoformat(),
                })
                produced += 1

        if produced == 0:
            no_data += 1
        if i % 20 == 0:
            log.info("  %d/%d islendi, %d gozlem", i, len(tickers), len(rows))

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(rows, indent=2), encoding="utf-8")

    by_name: dict[str, int] = {}
    for row in rows:
        by_name[row["name"]] = by_name.get(row["name"], 0) + 1

    print()
    print("=" * 64)
    print("MUHASEBE ANOMALISI VERISI")
    print("=" * 64)
    print(f"  sembol           : {len(tickers)}")
    print(f"  CIK bulunamadi   : {missing_cik}")
    print(f"  veri uretmeyen   : {no_data}")
    print(f"  toplam gozlem    : {len(rows)}")
    print()
    for name, count in sorted(by_name.items()):
        print(f"    {name:<22} {count:>6}")
    print()
    print(f"  yazildi: {args.output}")
    print("=" * 64)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
