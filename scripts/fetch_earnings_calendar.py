#!/usr/bin/env python
"""GELECEK kazanc aciklama tarihleri — bosluk riski korumasi.

NEDEN KRITIK (yakalanan acik, 2026-09-14):
  `BlackoutChecker` kazanc penceresinde pozisyon acmayi engeller:
  aciklamadan 2 gun once, 1 gun sonra. Kod yazilmis ve test edilmis.

  AMA TAKVIM BOMBOSTU. `MarketCalendar.add_events` hicbir yerden
  cagrilmiyordu; orkestrator takvimi bos kuruyor ve bos birakiyordu.
  Olculdu: 30 gunluk pencerede kayitli olay sayisi SIFIR.

  Yani olay tabanli korumalarin TAMAMI (kazanc + makro) kodda vardi
  ve HIC CALISMADI.

BUNUN NEDEN EN ONEMLI KORUMA OLDUGU:
  Stop emri yalnizca piyasa ACIKKEN korur. Kazanc aciklamalari
  neredeyse her zaman kapanistan SONRA yapilir ve ertesi gun fiyat
  bosluklu acilir. %20 asagi acilan bir hissede, girisin %8 altindaki
  stop %20'de dolar — yani stop seni orada KORUMAZ.

  Sistemimiz pozisyonlari 5-10 gun tutuyor, yani her pozisyon birden
  fazla gece disarida kaliyor. Aciklama penceresinden kacinmak,
  bosluk riskine karsi elimizdeki EN ETKILI aractir.

KAYNAK: yfinance `Ticker.calendar` -> "Earnings Date".
  Tahmini tarihtir ve sirket degistirebilir. Bu yuzden pencere
  genis tutulur (2 gun once / 1 gun sonra) — kesin saat degil,
  KACINILACAK BOLGE tanimlanir.

Kullanim:
    ruki fetch_earnings_calendar
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.data.universe import Universe  # noqa: E402

log = logging.getLogger("earnings_cal")
ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data" / "earnings_calendar.json"


def main() -> int:
    parser = argparse.ArgumentParser(description="Gelecek kazanc tarihleri")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--sleep", type=float, default=0.2)
    parser.add_argument("--max-days-ahead", type=int, default=120)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    import yfinance as yf

    tickers = Universe.from_yaml().tickers
    log.info("%d sembol icin kazanc tarihi araniyor", len(tickers))

    bugun = date.today()
    out: dict[str, str] = {}
    bulunamayan = 0

    for i, t in enumerate(tickers, 1):
        try:
            cal = yf.Ticker(t).calendar or {}
            ed = cal.get("Earnings Date")
            if isinstance(ed, list):
                ed = ed[0] if ed else None
        except Exception as exc:  # noqa: BLE001 — tek sembol tum isi dusurmez
            log.debug("%s kazanc tarihi alinamadi: %s", t, exc)
            ed = None

        if ed is None or not hasattr(ed, "year"):
            bulunamayan += 1
        else:
            gun = ed if isinstance(ed, date) else ed.date()
            # GECMIS veya COK UZAK tarih alinmaz: gecmis tarih bir
            # karartma uretmez, cok uzak tarih ise henuz tahmindir ve
            # aciklamaya kadar birkac kez degisir.
            if bugun <= gun <= bugun + timedelta(days=args.max_days_ahead):
                out[t] = gun.isoformat()
            else:
                bulunamayan += 1

        if i % 100 == 0:
            args.output.write_text(json.dumps(out, indent=0, sort_keys=True))
            log.info("  %d/%d — %d tarih bulundu", i, len(tickers), len(out))
        time.sleep(args.sleep)

    args.output.write_text(json.dumps(out, indent=0, sort_keys=True))

    yakin = sum(1 for d in out.values()
                if (date.fromisoformat(d) - bugun).days <= 7)
    print()
    print("=" * 60)
    print(f"  tarih bulunan       : {len(out):>5} / {len(tickers)}")
    print(f"  bulunamayan         : {bulunamayan:>5}")
    print(f"  ONUMUZDEKI 7 GUNDE  : {yakin:>5}  <- bunlarda pozisyon ACILMAZ")
    print(f"  yazildi: {args.output}")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
