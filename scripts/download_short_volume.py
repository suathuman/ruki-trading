#!/usr/bin/env python
"""FINRA gunluk kisa satis hacmini indirir.

Ucuncu bagimsiz veri kaynagi: ne fiyattan ne bilancodan turetilebilir.
Boehmer, Jones & Zhang (2008) kisa satici akisinin bilgilendirici
oldugunu belgeledi.

Kullanim:
    ruki download_short_volume --start 2021-01-01
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from src.data.short_volume import DAILY_URL, parse_daily_file, trading_days  # noqa: E402

log = logging.getLogger("short")
OUTPUT = Path(__file__).resolve().parents[1] / "data" / "short_volume.json"


def main() -> int:
    parser = argparse.ArgumentParser(description="FINRA kisa hacim indir")
    parser.add_argument("--start", default="2021-01-01")
    parser.add_argument("--end", default="2026-09-01")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--pause", type=float, default=0.15)
    parser.add_argument(
        "--universe", type=Path,
        default=Path(__file__).resolve().parents[1] / "data" / "expanded_universe.json",
        help="yalnizca bu semboller saklanir (dosya boyutu icin)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    import os

    import requests

    user_agent = os.environ.get("EDGAR_USER_AGENT", "ruki-research")

    keep: set[str] | None = None
    if args.universe.exists():
        keep = set(json.loads(args.universe.read_text()))
        log.info("evren filtresi: %d sembol", len(keep))

    session = requests.Session()
    days = trading_days(date.fromisoformat(args.start), date.fromisoformat(args.end))
    log.info("%d is gunu denenecek", len(days))

    # ticker -> [(gun, kisa hacim, toplam hacim), ...]
    out: dict[str, list] = {}
    fetched = missing = 0

    for i, day in enumerate(days, 1):
        url = DAILY_URL.format(day=day.strftime("%Y%m%d"))
        try:
            resp = session.get(url, headers={"User-Agent": user_agent}, timeout=60)
        except Exception as exc:  # noqa: BLE001
            log.debug("%s alinamadi: %s", day, exc)
            missing += 1
            continue

        if resp.status_code != 200:
            # Tatil gunlerinde dosya yoktur — bu normal, hata degil.
            missing += 1
            continue

        for record in parse_daily_file(resp.text):
            if keep is not None and record.ticker not in keep:
                continue
            out.setdefault(record.ticker, []).append(
                [record.day.isoformat(), record.short_volume, record.total_volume]
            )
        fetched += 1

        if args.pause:
            time.sleep(args.pause)
        if i % 100 == 0:
            log.info("  %d/%d gun, %d sembol, %d dosya alindi",
                     i, len(days), len(out), fetched)

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(out), encoding="utf-8")

    total = sum(len(v) for v in out.values())
    print()
    print("=" * 64)
    print("FINRA GUNLUK KISA HACIM")
    print("=" * 64)
    print(f"  alinan gun       : {fetched:,}")
    print(f"  bulunamayan gun  : {missing:,}  (tatiller dahil)")
    print(f"  sembol           : {len(out):,}")
    print(f"  gozlem           : {total:,}")
    if out:
        print(f"  sembol basina ort: {total / len(out):.0f} gun")
    print()
    print(f"  yazildi: {args.output}")
    print("=" * 64)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
