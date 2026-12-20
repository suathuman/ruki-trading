#!/usr/bin/env python
"""Intraday veri birikimi — HER GUN calismali.

NEDEN KRITIK:
  Ucretsiz kaynaklarda intraday gecmis KAYAN bir penceredir: yfinance
  15dk mumlari icin yalnizca son ~60 gunu verir. Bugun indirilmeyen bir
  gun, YARIN ARTIK ALINAMAZ.

  Bolum 2.1'in asil iddiasi (haber sonrasi 5-60 dakikalik surukleme)
  yalnizca intraday veriyle test edilebilir. O testi yapabilmek icin
  once veri BIRIKMELIDIR ve birikim bugun baslamalidir — geciken her
  gun kalici bir kayiptir.

  Bu betik idempotenttir: ayni gun birden fazla calisirsa mumlar upsert
  edilir, tekrar olusmaz.

crontab (her islem gunu, kapanistan sonra):
    30 21 * * 1-5  cd /opt/ruki && .venv/bin/ruki accumulate_intraday

Kullanim:
    ruki accumulate_intraday
    ruki accumulate_intraday --timeframe 5m --days 55
"""

from __future__ import annotations

import argparse
import dataclasses
import logging
import sys
import time
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import func, select  # noqa: E402

from src.data.historical import fetch_candles, store_candles  # noqa: E402
from src.data.quality import check_candles  # noqa: E402
from src.data.universe import Universe  # noqa: E402
from src.db.models import Candle  # noqa: E402
from src.db.session import create_all, get_engine, session_scope  # noqa: E402
from src.utils.timeutils import now_utc  # noqa: E402

log = logging.getLogger("accumulate_intraday")

# yfinance kayan pencere sinirlari (gun).
PROVIDER_LIMITS = {"1m": 7, "5m": 58, "15m": 58, "30m": 58, "1h": 700}


def main() -> int:
    parser = argparse.ArgumentParser(description="Ruki intraday veri birikimi")
    parser.add_argument("--timeframe", default="15m", choices=list(PROVIDER_LIMITS))
    parser.add_argument(
        "--prepost", action="store_true",
        help="seans oncesi/sonrasi mumlari da topla; AYRI etikete yazilir "
             "(orn. 15m -> 15m_ext), normal seans serisi BOZULMAZ",
    )
    parser.add_argument("--days", type=int, help="varsayilan: saglayici siniri")
    parser.add_argument("--tickers", help="virgullu; verilmezse universe.yaml")
    parser.add_argument("--sleep", type=float, default=0.4)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s")

    days = args.days or PROVIDER_LIMITS[args.timeframe]

    # ─── UZATILMIS SEANS AYRI ETIKETE YAZILIR ────────────────────────
    #
    # Ayni etikete yazmak, MEVCUT olculerin anlamini sessizce
    # degistirirdi: 15dk serisi uzerinde yapilmis her olcum (edge,
    # stop dagilimi, maliyet) normal seans varsayimiyla uretildi.
    # Uzatilmis mumlari ayni seriye karistirmak, o olcumleri
    # karsilastirilamaz hale getirir ve fark FARK EDILMEZ.
    #
    # Uzatilmis seans "daha fazla mum" DEGIL, farkli bir rejimdir:
    # hacim dusuk, spread genistir. Ayri olculmeli, sonra birlestirilip
    # birlestirilmeyecegine OLCUM karar vermeli.
    etiket = f"{args.timeframe}_ext" if args.prepost else args.timeframe
    universe = Universe.from_yaml()
    tickers = (
        [t.strip().upper() for t in args.tickers.split(",")]
        if args.tickers
        else universe.tickers + universe.benchmarks
    )
    if args.limit:
        tickers = tickers[: args.limit]

    end = now_utc()
    start = end - timedelta(days=days)
    create_all(get_engine())

    log.info(
        "%s birikimi: %d sembol, %s -> %s (saglayici penceresi %d gun)",
        etiket, len(tickers), start.date(), end.date(), days,
    )

    added = failed = 0
    with session_scope() as session:
        before = session.execute(
            select(func.count()).select_from(Candle).where(Candle.timeframe == etiket)
        ).scalar_one()

        for i, ticker in enumerate(tickers, 1):
            try:
                result = fetch_candles(
                    ticker, args.timeframe, start, end,
                    prefer="yfinance", prepost=args.prepost,
                )
                if args.prepost:
                    # Saklama etiketi degisir, CEKME etiketi degismez:
                    # yfinance yine "15m" ister, biz "15m_ext" yazariz.
                    result = dataclasses.replace(result, timeframe=etiket)
                if result.frame.empty:
                    failed += 1
                    log.warning("[%d/%d] %s: veri yok", i, len(tickers), ticker)
                    continue
                report = check_candles(result.frame, ticker, etiket)
                rows = store_candles(session, result)
                added += rows
                if i % 25 == 0:
                    session.commit()
                    log.info("[%d/%d] %s: %d mum — %s", i, len(tickers), ticker, rows, report)
            except Exception as exc:  # noqa: BLE001
                failed += 1
                log.error("[%d/%d] %s: %s", i, len(tickers), ticker, exc)
            time.sleep(args.sleep)

        session.commit()
        after = session.execute(
            select(func.count()).select_from(Candle).where(Candle.timeframe == etiket)
        ).scalar_one()
        span = session.execute(
            select(func.min(Candle.ts), func.max(Candle.ts)).where(
                Candle.timeframe == etiket
            )
        ).one()

    log.info(
        "bitti: %d satir islendi, %d YENI mum, %d basarisiz",
        added, after - before, failed,
    )
    if span[0]:
        log.info("birikmis pencere: %s -> %s (%d mum)", span[0].date(), span[1].date(), after)
        coverage = (span[1] - span[0]).days
        if coverage > days:
            log.info(
                "SAGLAYICI PENCERESINDEN %d GUN FAZLA veri birikti — birikim calisiyor",
                coverage - days,
            )
    return 0 if added else 1


if __name__ == "__main__":
    raise SystemExit(main())
