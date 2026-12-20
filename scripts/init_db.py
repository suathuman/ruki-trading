#!/usr/bin/env python
"""Veritabani semasini kurar (Bolum 25/3)."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.data.universe import Universe  # noqa: E402
from src.db.session import create_all, database_url, drop_all, get_engine, session_scope  # noqa: E402

log = logging.getLogger("init_db")


def main() -> int:
    parser = argparse.ArgumentParser(description="Ruki veritabani kurulumu")
    parser.add_argument("--drop", action="store_true", help="once tum tablolari sil")
    parser.add_argument("--seed-symbols", action="store_true", help="evren sembollerini ekle")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
    engine = get_engine()
    log.info("veritabani: %s", database_url().rsplit("@", 1)[-1])

    if args.drop:
        drop_all(engine)
        log.warning("tum tablolar silindi")

    create_all(engine)
    log.info("sema kuruldu")

    if args.seed_symbols:
        from src.db.models import Symbol

        universe = Universe.from_yaml()
        added = 0
        with session_scope() as session:
            existing = {t for (t,) in session.query(Symbol.ticker).all()}
            for ticker in universe.tickers:
                if ticker in existing:
                    continue
                session.add(Symbol(ticker=ticker, sector=universe.sector_of(ticker)))
                added += 1
        log.info("%d sembol eklendi", added)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
