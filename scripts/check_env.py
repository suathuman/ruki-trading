#!/usr/bin/env python
"""Hazirlik kontrolu — demo'ya baslamadan once ne eksik?

DEGERLERI ASLA GOSTERMEZ, yalnizca DOLU/BOS bildirir. Anahtar
degerleri ekrana basmak, onlari terminal gecmisine ve ekran
goruntulerine yazmak demektir.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

# (degisken, zorunlu mu, aciklama)
REQUIRED = [
    ("RUKI_ENV", True, "demo olmali"),
    ("EDGAR_USER_AGENT", True, "gercek isim + e-posta"),
    ("CAPITAL_API_KEY", True, "Capital.com API anahtari"),
    ("CAPITAL_IDENTIFIER", True, "Capital.com hesap e-postasi"),
    ("CAPITAL_PASSWORD", True, "custom password (hesap sifresi DEGIL)"),
    ("ALPACA_API_KEY", False, "opsiyonel — daha temiz veri"),
    ("FINNHUB_API_KEY", False, "opsiyonel — haber akisi"),
    ("FRED_API_KEY", False, "opsiyonel — makro veri"),
]


def main() -> int:
    print("=" * 64)
    print("HAZIRLIK KONTROLU")
    print("=" * 64)
    print()

    missing = []
    for name, required, note in REQUIRED:
        value = os.environ.get(name, "")
        if value:
            mark, state = "X", f"dolu ({len(value)} karakter)"
        elif required:
            mark, state = " ", "EKSIK"
            missing.append(name)
        else:
            mark, state = "-", "bos (opsiyonel)"
        print(f"  [{mark}] {name:<22} {state}")
        if not value and required:
            print(f"        -> {note}")

    env = os.environ.get("RUKI_ENV", "")
    if env and env != "demo":
        print()
        print(f"  UYARI: RUKI_ENV={env}. Demo icin 'demo' olmali.")
        missing.append("RUKI_ENV")

    print()
    print("-" * 64)

    # Altyapi
    try:
        from sqlalchemy import func, select

        from src.db.models import Candle
        from src.db.session import session_scope

        with session_scope() as session:
            count = session.execute(select(func.count()).select_from(Candle)).scalar()
        print(f"  [X] Veritabani            {count:,} mum")
    except Exception as exc:  # noqa: BLE001
        print(f"  [ ] Veritabani            ERISILEMIYOR: {exc}")
        print("        -> docker compose up -d")
        missing.append("veritabani")

    print()
    if missing:
        print(f"  {len(missing)} EKSIK. Doldurunca:")
        print("      ruki verify_demo --with-order")
        return 1

    print("  HER SEY HAZIR. Sirada:")
    print("      ruki verify_demo --with-order")
    print("=" * 64)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
