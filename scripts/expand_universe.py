#!/usr/bin/env python
"""Evreni genisletir — kesitsel anomaliler icin GENISLIK.

NEDEN GEREKLI:
  Dort muhasebe anomalisi 190 buyuk kapitalizasyonlu hissede olculdu ve
  hicbiri gecmedi. Ama o olcumun kendisi supheliydi: bu anomaliler
  literaturde 3000+ hisseyle ve ozellikle KUCUK kapitalizasyonda
  belgelendi. 190 isimle ust/alt %20 dilim yalnizca 38 hisse eder —
  kesitsel bir sinyali olcmek icin ince bir dilim.

  Bu betik evreni SEC'in tam dosyalayan sirket listesinden kurar ve
  likidite filtresinden gecirir.

SURVIVORSHIP:
  yfinance borsadan CIKMIS sembollerin verisini de dondurur (test
  edildi: BBBY calisti). Liste SEC'ten geldigi ve "bugun endekste
  olanlar" olmadigi icin hayatta kalma yanliligi buyuk olcude
  kirilir — Bolum 15.2'nin istedigi budur.

LIKIDITE FILTRESI (spread asil dusman — Bolum 3.3):
  fiyat >= 5 $        : kurus hisseleri spread'de bogulur
  gunluk hacim*fiyat  : >= 1 M$ ortalama
  en az 500 seans     : kesitsel siralama icin yeterli gecmis

Kullanim:
    ruki expand_universe --limit 3000
    ruki expand_universe --limit 3000 --store   # DB'ye yaz
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

log = logging.getLogger("evren")
OUTPUT = Path(__file__).resolve().parents[1] / "data" / "expanded_universe.json"

MIN_PRICE = 5.0
MIN_DOLLAR_VOLUME = 1_000_000.0
MIN_SESSIONS = 500
BATCH_SIZE = 200


def sec_tickers() -> dict[str, str]:
    """SEC'in dosyalayan sirket listesi: ticker -> CIK."""
    from src.data.news.edgar_historical import EdgarHistorical

    return EdgarHistorical().ticker_to_cik()


def download_batch(symbols: list[str], start: str, end: str) -> dict[str, pd.DataFrame]:
    """Bir grup sembolu tek cagriyla ceker."""
    import yfinance as yf

    frames: dict[str, pd.DataFrame] = {}
    try:
        raw = yf.download(
            symbols, start=start, end=end, auto_adjust=True,
            progress=False, threads=True, group_by="ticker",
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("grup indirilemedi: %s", exc)
        return frames

    if raw is None or raw.empty:
        return frames

    for symbol in symbols:
        try:
            frame = raw[symbol] if len(symbols) > 1 else raw
        except (KeyError, TypeError):
            continue
        if frame is None or frame.empty:
            continue
        frame = frame.dropna(subset=["Close"])
        if len(frame) < MIN_SESSIONS:
            continue
        frames[symbol] = frame
    return frames


def passes_liquidity(frame: pd.DataFrame) -> tuple[bool, dict]:
    """Likidite filtresi ve olculen degerler."""
    closes = frame["Close"].to_numpy(dtype=float)
    volumes = frame["Volume"].to_numpy(dtype=float)
    median_price = float(np.median(closes))
    dollar_volume = float(np.median(closes * volumes))
    stats = {
        "sessions": int(len(frame)),
        "median_price": round(median_price, 2),
        "median_dollar_volume": round(dollar_volume, 0),
    }
    ok = (
        median_price >= MIN_PRICE
        and dollar_volume >= MIN_DOLLAR_VOLUME
        and len(frame) >= MIN_SESSIONS
    )
    return ok, stats


def store(frames: dict[str, pd.DataFrame]) -> int:
    """Mumlari DB'ye yazar."""
    from src.data.historical import FetchResult, store_candles
    from src.db.session import session_scope

    written = 0
    with session_scope() as session:
        for ticker, frame in frames.items():
            tidy = pd.DataFrame({
                "ts": pd.to_datetime(frame.index, utc=True),
                "open": frame["Open"].to_numpy(dtype=float),
                "high": frame["High"].to_numpy(dtype=float),
                "low": frame["Low"].to_numpy(dtype=float),
                "close": frame["Close"].to_numpy(dtype=float),
                "volume": frame["Volume"].to_numpy(dtype=float),
            })
            result = FetchResult(
                ticker=ticker, timeframe="1d", frame=tidy, source="yfinance",
            )
            written += store_candles(session, result)
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description="Evreni genislet")
    parser.add_argument("--limit", type=int, default=3000, help="denenecek sembol")
    parser.add_argument("--start", default="2018-01-01")
    parser.add_argument("--end", default="2026-09-01")
    parser.add_argument("--store", action="store_true", help="DB'ye yaz")
    parser.add_argument(
        "--retry-missing", action="store_true",
        help="mevcut ciktida OLMAYAN sembolleri, hiz limitine takilmamak "
             "icin partiler arasi bekleyerek tekrar dener",
    )
    parser.add_argument(
        "--pause", type=float, default=0.0,
        help="partiler arasi bekleme (sn). yfinance hiz limiti icin.",
    )
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    log.info("SEC sembol listesi aliniyor...")
    cik_map = sec_tickers()
    # SEC listesi buyukten kucuge CIK sirasinda degil; deterministik
    # olmasi icin alfabetik alinir.
    symbols = sorted(cik_map)[: args.limit] if args.limit else sorted(cik_map)

    accepted: dict[str, dict] = {}
    if args.retry_missing and args.output.exists():
        # HIZ LIMITI TELAFISI. yfinance yogun kullanimda HTTP 429 doner
        # ve o partideki TUM semboller "veri yok" gorunur — oysa veri
        # vardir, yalnizca reddedilmistir. Ilk gecisde 5.600-8.600
        # arasinda kabul orani %25'ten SIFIRA dustu; bu bir veri
        # gercegi degil, kisitlama izidir.
        #
        # Bu mod, daha once kabul edilmis sembolleri atlar ve kalanlari
        # partiler arasi bekleyerek yeniden dener.
        accepted = json.loads(args.output.read_text())
        remaining = [s for s in symbols if s not in accepted]
        log.info(
            "tekrar denemesi: %d kabul edilmis atlaniyor, %d sembol kaldi",
            len(accepted), len(remaining),
        )
        symbols = remaining

    log.info("%d sembol denenecek (SEC'te toplam %d)", len(symbols), len(cik_map))
    rejected = 0
    no_data = 0
    started = time.time()

    for i in range(0, len(symbols), BATCH_SIZE):
        batch = symbols[i : i + BATCH_SIZE]
        frames = download_batch(batch, args.start, args.end)
        no_data += len(batch) - len(frames)

        keep: dict[str, pd.DataFrame] = {}
        for ticker, frame in frames.items():
            ok, stats = passes_liquidity(frame)
            if not ok:
                rejected += 1
                continue
            stats["cik"] = cik_map.get(ticker, "")
            accepted[ticker] = stats
            keep[ticker] = frame

        if args.store and keep:
            store(keep)

        if args.pause > 0 and i + BATCH_SIZE < len(symbols):
            time.sleep(args.pause)

        elapsed = time.time() - started
        done = min(i + BATCH_SIZE, len(symbols))
        log.info(
            "  %d/%d islendi, %d kabul, %d elendi (%.0f sn)",
            done, len(symbols), len(accepted), rejected, elapsed,
        )

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(accepted, indent=2), encoding="utf-8")

    prices = [s["median_price"] for s in accepted.values()]
    volumes = [s["median_dollar_volume"] for s in accepted.values()]

    print()
    print("=" * 72)
    print("GENISLETILMIS EVREN")
    print("=" * 72)
    print(f"  denenen sembol      : {len(symbols):,}")
    print(f"  veri yok/yetersiz   : {no_data:,}")
    print(f"  likiditeden elenen  : {rejected:,}")
    print(f"  KABUL EDILEN        : {len(accepted):,}")
    if accepted:
        print()
        print(f"  medyan fiyat        : {np.median(prices):,.2f} $")
        print(f"  medyan gunluk hacim : {np.median(volumes):,.0f} $")
        print(f"  en kucuk hacim      : {min(volumes):,.0f} $")
        print()
        print("  Kesitsel dilim genisligi (ust/alt %20):")
        print(f"    {int(len(accepted) * 0.2):,} hisse/dilim "
              f"(onceki evren: 38)")
    print()
    print(f"  yazildi: {args.output}")
    if args.store:
        print("  fiyat verisi DB'ye yazildi.")
    print("=" * 72)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
