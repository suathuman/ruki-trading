#!/usr/bin/env python
"""Yillik vergi raporu (Bolum 21.3).

BU RAPOR HUKUKI VEYA VERGI TAVSIYESI DEGILDIR. Bir uzmana danisilmalidir.

Kullanim:
    ruki tax_report --year 2026
    ruki tax_report --year 2026 --csv beyan_2026.csv
    ruki tax_report --backfill-fx        # eksik kurlari goster
    ruki tax_report --backfill-fx --apply
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.db.session import get_engine, session_scope  # noqa: E402
from src.reporting.tax import backfill_fx_rates, build_report  # noqa: E402

log = logging.getLogger("tax")


def main() -> int:
    parser = argparse.ArgumentParser(description="Ruki yillik vergi raporu")
    parser.add_argument("--year", type=int, default=date.today().year - 1)
    parser.add_argument("--environment", default="live",
                        help="paper/demo islemleri vergiye tabi DEGILDIR")
    parser.add_argument("--csv", type=Path, help="beyan CSV'sini bu dosyaya yaz")
    parser.add_argument("--backfill-fx", action="store_true",
                        help="eksik CHF kurlarini tarihsel veriyle doldur")
    parser.add_argument("--apply", action="store_true",
                        help="backfill'i GERCEKTEN uygula (varsayilan: kuru gosterme)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
    get_engine()

    if args.backfill_fx:
        with session_scope() as session:
            missing, filled = backfill_fx_rates(session, dry_run=not args.apply)
        if missing == 0:
            print("Kur kaydi eksik islem yok.")
            return 0
        mode = "UYGULANDI" if args.apply else "PROVA (--apply ile uygulanir)"
        print(f"{missing} islemde kur eksik, {filled} tanesi doldurulabilir — {mode}")
        print()
        print("NOT: kur ISLEM ANINDA kaydedilmelidir (Bolum 21.3). Buradaki")
        print("degerler gunluk cozunurluktedir; bu bir TELAFI islemidir.")
        return 0

    with session_scope() as session:
        report = build_report(session, args.year, args.environment)

    print(report.render())

    if args.csv:
        content = report.to_csv()
        if not content:
            print(f"\n{args.year} yilinda kapanmis islem yok — CSV yazilmadi.")
            return 0
        args.csv.write_text(content, encoding="utf-8")
        print(f"\nBeyan CSV'si yazildi: {args.csv} ({report.n} satir)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
