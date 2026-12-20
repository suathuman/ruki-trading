#!/usr/bin/env python
"""Tarihsel SEC EDGAR dosyalamalarini indirir (Bolum 7.4, Katman 0).

Anahtar GEREKMEZ — SEC yalnizca gercek bir User-Agent ister.

Kullanim:
    ruki download_filings --years 6
    ruki download_filings --tickers AAPL,MSFT --forms 8-K
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from src.data.news.edgar_historical import ITEM_CATALOG, EdgarHistorical, Filing  # noqa: E402
from src.data.universe import Universe  # noqa: E402
from src.db.session import create_all, get_engine, session_scope  # noqa: E402
from src.utils.timeutils import UTC  # noqa: E402

log = logging.getLogger("download_filings")


def store(session, filings: list[Filing]) -> int:  # noqa: ANN001
    """Dosyalamalari `news` tablosuna yazar (upsert)."""
    from src.db.models import NewsItem

    written = 0
    for f in filings:
        external_id = f"edgar:{f.accession}:{f.ticker}"
        existing = (
            session.query(NewsItem).filter(NewsItem.external_id == external_id).one_or_none()
        )
        values = {
            "source": "edgar",
            "published_at": f.timestamp_utc,
            "tickers": [f.ticker],
            "headline": f"{f.form}: {f.description}",
            "form_type": f.form,
            "url": (
                f"https://www.sec.gov/Archives/edgar/data/{int(f.cik)}/"
                f"{f.accession.replace('-', '')}/{f.primary_document}"
                if f.primary_document else None
            ),
            "direction": f.direction_hint,
            "importance": f.importance,
            "score_rationale": {
                "items": list(f.item_codes),
                "is_earnings": f.is_earnings,
                "report_date": str(f.report_date) if f.report_date else None,
                "source": "edgar_item_catalog",
            },
        }
        if existing:
            for k, v in values.items():
                setattr(existing, k, v)
        else:
            session.add(NewsItem(external_id=external_id, **values))
        written += 1
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description="Ruki EDGAR tarihsel indirici")
    parser.add_argument("--tickers", help="virgullu; verilmezse universe.yaml")
    parser.add_argument("--forms", default="8-K", help="virgullu form tipleri")
    parser.add_argument("--years", type=float, default=6.0)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
    )

    universe = Universe.from_yaml()
    tickers = (
        [t.strip().upper() for t in args.tickers.split(",")]
        if args.tickers else universe.tickers
    )
    if args.limit:
        tickers = tickers[: args.limit]

    forms = {f.strip() for f in args.forms.split(",")}
    since = date.today() - timedelta(days=int(args.years * 365.25))

    collector = EdgarHistorical()
    cik_map = collector.ticker_to_cik()
    log.info("%d sembol, formlar %s, %s sonrasi (CIK haritasi: %d)",
             len(tickers), sorted(forms), since, len(cik_map))

    create_all(get_engine())
    total = missing = 0
    item_counts: dict[str, int] = {}

    with session_scope() as session:
        for i, ticker in enumerate(tickers, 1):
            if ticker not in cik_map:
                missing += 1
                log.debug("[%d/%d] %s: CIK yok (ADR/ETF olabilir)", i, len(tickers), ticker)
                continue
            try:
                filings = collector.fetch_filings(ticker, forms=forms, since=since)
            except Exception as exc:  # noqa: BLE001
                log.error("[%d/%d] %s basarisiz: %s", i, len(tickers), ticker, exc)
                continue

            for f in filings:
                for code in f.item_codes:
                    item_counts[code] = item_counts.get(code, 0) + 1

            written = store(session, filings)
            total += written
            earnings = sum(1 for f in filings if f.is_earnings)
            log.info("[%d/%d] %s: %d dosyalama (%d kazanc)", i, len(tickers), ticker, written, earnings)
            if i % 20 == 0:
                session.commit()

    log.info("bitti: %d dosyalama, %d sembol CIK'siz", total, missing)
    if item_counts:
        top = sorted(item_counts.items(), key=lambda x: -x[1])[:10]
        log.info("en sik item kodlari:")
        for code, count in top:
            log.info("   %s  %5d  %s", code, count, ITEM_CATALOG.get(code, ("?",))[0])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
