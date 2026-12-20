#!/usr/bin/env python
"""8-K (maddi olay) bildirim gecmisi — RISK girdisi.

NEDEN GETIRI SINYALI DEGIL RISK GIRDISI:
  8-K "onemli bir sey oldu" demektir: satin alma, yonetici ayrilmasi,
  onemli sozlesme, iflas basvurusu. YONU BELIRSIZDIR — ayni olay
  hedefte +%20, alicida -%5 olabilir. Icerigi ayristirmadan yon
  cikarilamaz.

  Ama bir sey KESIN soyler: o sirkette oynaklik yukseldi. Sistemimiz
  pozisyonlari 5-10 gun tutuyor ve her biri defalarca gece disarida
  kaliyor. Iyi kurulmus soru su:

      TUTTUGUMUZ pozisyonda 8-K cikmasi getiriyi bozuyor mu?

  Cevap evetse, kural nettir: 8-K cikan pozisyondan cikilir ya da
  boyut kuculur. Bu bir GETIRI arayisi degil ZARAR onlemedir.

KAYNAK: SEC gunluk dizini — Form 4 ile ayni yol, ayni hiz siniri.

Kullanim:
    ruki download_8k --start 2024-01-01
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import requests  # noqa: E402

log = logging.getLogger("8k")
ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data" / "filings_8k.json"
DAILY_INDEX = "https://www.sec.gov/Archives/edgar/daily-index/{yil}/QTR{q}/form.{gun}.idx"
ISTEK_ARASI = 0.125


def main() -> int:
    parser = argparse.ArgumentParser(description="8-K bildirim gecmisi")
    parser.add_argument("--start", default="2024-01-01")
    parser.add_argument("--end", default=date.today().isoformat())
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env", override=False)
    ua = os.environ.get("EDGAR_USER_AGENT")
    if not ua:
        log.error("EDGAR_USER_AGENT tanimli degil — SEC kimlik ister")
        return 1

    from src.data.universe import Universe

    s = requests.Session()
    s.headers["User-Agent"] = ua

    # CIK -> ticker, YALNIZCA evren icin (gunde ~200 8-K'nin cogu bizi
    # ilgilendirmiyor).
    universe = set(Universe.from_yaml().tickers)
    tm = s.get("https://www.sec.gov/files/company_tickers.json", timeout=60).json() or {}
    cik_map = {
        str(r.get("cik_str", "")).lstrip("0"): str(r.get("ticker", "")).upper()
        for r in tm.values()
        if str(r.get("ticker", "")).upper() in universe
    }
    log.info("evren %d sembol, CIK eslemesi %d", len(universe), len(cik_map))

    bas, son = date.fromisoformat(args.start), date.fromisoformat(args.end)
    olaylar: dict[str, list[str]] = defaultdict(list)
    gun_sayisi = 0

    d = bas
    while d <= son:
        if d.weekday() < 5:          # hafta sonu dizini yok
            q = (d.month - 1) // 3 + 1
            try:
                r = s.get(DAILY_INDEX.format(yil=d.year, q=q, gun=f"{d:%Y%m%d}"), timeout=60)
                if r.status_code == 200:
                    gun_sayisi += 1
                    for satir in r.text.splitlines():
                        if not satir.startswith("8-K "):
                            continue
                        parcalar = satir.split()
                        if len(parcalar) < 5:
                            continue
                        try:
                            cik = parcalar[-1].split("/data/")[1].split("/")[0].lstrip("0")
                        except (IndexError, AttributeError):
                            continue
                        t = cik_map.get(cik)
                        if t:
                            olaylar[t].append(d.isoformat())
            except Exception as exc:  # noqa: BLE001
                log.debug("%s dizini alinamadi: %s", d, exc)
            time.sleep(ISTEK_ARASI)
        if gun_sayisi and gun_sayisi % 100 == 0:
            args.output.write_text(json.dumps({k: sorted(set(v)) for k, v in olaylar.items()}))
            log.info("  %s — %d gun, %d sembolde olay", d, gun_sayisi, len(olaylar))
        d += timedelta(days=1)

    temiz = {k: sorted(set(v)) for k, v in olaylar.items()}
    args.output.write_text(json.dumps(temiz))
    toplam = sum(len(v) for v in temiz.values())
    print()
    print("=" * 56)
    print(f"  taranan islem gunu : {gun_sayisi:>7,}")
    print(f"  8-K bildirimi      : {toplam:>7,}")
    print(f"  olayi olan sembol  : {len(temiz):>7,} / {len(universe)}")
    if gun_sayisi:
        print(f"  gunde ortalama     : {toplam/gun_sayisi:>7.1f}")
    print(f"  yazildi: {args.output}")
    print("=" * 56)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
