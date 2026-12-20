#!/usr/bin/env python
"""Opsiyon zinciri anlik goruntusu biriktirir (gunluk calistirilir).

NEDEN BIRIKTIRME, NEDEN BACKTEST DEGIL:
  Sembol bazinda tarihsel opsiyon verisi ucretsiz MEVCUT DEGIL
  (CBOE 403, OCC 403, yfinance yalnizca anlik). Detay ve denenen
  kaynaklar: src/data/options_flow.py

  Yani bu sinyal bugun olculemez. Olculebilmesi icin veri bugunden
  itibaren toplanmalidir. Betik tam olarak bunu yapar ve shadow
  mode ile ayni felsefeyi izler: once veri, sonra karar.

CALISTIRMA:
    ruki accumulate_options              # bir kez
    ruki accumulate_options --limit 200  # ilk 200 sembol

  Gunluk otomatik calisma icin orkestratore is olarak eklenebilir;
  seans kapanisindan sonra calistirmak en tutarli goruntuyu verir.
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

from src.data.options_flow import OptionsBook, summarise_chain  # noqa: E402

log = logging.getLogger("opsiyon")
DATA = Path(__file__).resolve().parents[1] / "data"
OUTPUT = DATA / "options_snapshots.jsonl"

# En yakin kac vade toplanacak. Yakin vadeler akisin cogunu tasir;
# uzak vadeler likit degildir ve istek sayisini bosuna artirir.
EXPIRIES_PER_SYMBOL = 2


def main() -> int:
    parser = argparse.ArgumentParser(description="Opsiyon zinciri biriktir")
    parser.add_argument("--limit", type=int, help="yalnizca ilk N sembol")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--pause", type=float, default=0.2)
    parser.add_argument("--status", action="store_true",
                        help="yalnizca birikmis veriyi ozetle")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    if args.status:
        return _status(args.output)

    universe_file = DATA / "expanded_universe.json"
    if not universe_file.exists():
        print("Once calistirin: ruki expand_universe")
        return 1
    tickers = sorted(json.loads(universe_file.read_text()))
    if args.limit:
        tickers = tickers[: args.limit]

    import yfinance as yf

    today = date.today()

    # Ayni gun icin tekrar yazmayi onle.
    already: set[str] = set()
    if args.output.exists():
        for line in args.output.read_text().splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if row.get("day") == today.isoformat():
                already.add(row["ticker"])
    if already:
        log.info("bugun icin %d sembol zaten kayitli, atlanacak", len(already))

    written = failed = 0
    args.output.parent.mkdir(parents=True, exist_ok=True)

    with args.output.open("a", encoding="utf-8") as handle:
        for i, ticker in enumerate(tickers, 1):
            if ticker in already:
                continue
            try:
                instrument = yf.Ticker(ticker)
                expiries = instrument.options
                if not expiries:
                    failed += 1
                    continue

                history = instrument.history(period="1d")
                if history is None or history.empty:
                    failed += 1
                    continue
                spot = float(history["Close"].iloc[-1])

                calls_frames, puts_frames = [], []
                for expiry in expiries[:EXPIRIES_PER_SYMBOL]:
                    chain = instrument.option_chain(expiry)
                    calls_frames.append(chain.calls)
                    puts_frames.append(chain.puts)

                import pandas as pd

                snapshot = summarise_chain(
                    ticker, today, spot,
                    pd.concat(calls_frames) if calls_frames else None,
                    pd.concat(puts_frames) if puts_frames else None,
                )
                if snapshot is None:
                    failed += 1
                    continue
                handle.write(json.dumps(snapshot.as_dict()) + "\n")
                written += 1
            except Exception as exc:  # noqa: BLE001
                log.debug("%s alinamadi: %s", ticker, exc)
                failed += 1

            if args.pause:
                time.sleep(args.pause)
            if i % 100 == 0:
                log.info("  %d/%d, %d yazildi, %d basarisiz",
                         i, len(tickers), written, failed)

    print()
    print("=" * 64)
    print(f"OPSIYON ANLIK GORUNTUSU — {today}")
    print("=" * 64)
    print(f"  yazilan  : {written:,}")
    print(f"  basarisiz: {failed:,}")
    print(f"  dosya    : {args.output}")
    print()
    _status(args.output)
    return 0


def _status(path: Path) -> int:
    if not path.exists():
        print("  Henuz veri yok.")
        return 0

    from src.data.options_flow import OptionsSnapshot

    book = OptionsBook()
    for line in path.read_text().splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        book.add(OptionsSnapshot(
            ticker=row["ticker"], day=date.fromisoformat(row["day"]),
            spot=row["spot"], call_volume=row["call_volume"],
            put_volume=row["put_volume"], call_open_interest=row["call_oi"],
            put_open_interest=row["put_oi"], otm_put_iv=row["otm_put_iv"],
            otm_call_iv=row["otm_call_iv"], n_contracts=row["n_contracts"],
        ))
    book.sort()
    coverage = book.coverage()

    print("  BIRIKMIS VERI")
    print(f"    sembol        : {coverage['tickers']:,}")
    print(f"    anlik goruntu : {coverage['snapshots']:,}")
    print(f"    gun           : {coverage['days']}")
    print(f"    aralik        : {coverage['first']} -> {coverage['last']}")
    print()
    if book.is_measurable():
        print("    OLCULEBILIR: yeterli gecmis birikti.")
        print("    Sinyal olcumu icin: ruki measure_signals")
    else:
        need = 60 - coverage["days"]
        print(f"    HENUZ OLCULEMEZ: {need} is gunu daha gerekiyor.")
        print("    Yetersiz veriyle olcup 'calismiyor' demek, olcmemekten kotudur.")
    print("=" * 64)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
