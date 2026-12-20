#!/usr/bin/env python
"""GERCEK SPREAD birikimi — saat dilimine gore.

NEDEN GEREKLI (2026-09-11'de tikanan olcum):
  Broker bu hisselerde 08:00-00:00 UTC islem sunuyor, sistem
  13:30-20:00 kullaniyor — pencerenin %41'i. Kullanilmayan 9.5 saatte
  edge var mi diye olculdugunde umut verici bir iz cikti
  (seans oncesi mean_reversion +0.55R).

  AMA O OLCUM GECERSIZDI: maliyet olarak normal seans spread'i
  (0.35R) varsayilmisti. Uzatilmis seansta hacim dusuk, spread genis.
  Gercek maliyet iki-uc kat yuksekse o +0.55 negatife doner.

  Gecmis spread verisi ALINAMAZ — hicbir ucretsiz kaynak saklamaz.
  Tek yol bugunden itibaren TOPLAMAK.

NE TOPLAR:
  Her calistiginda, izlenen sembollerin anlik bid/ask'ini ve saatini
  kaydeder. Gun icinde duzenli calistirilinca saat dilimine gore
  spread profili cikar:

      08:00-13:30  seans oncesi
      13:30-20:00  normal
      20:00-00:00  seans sonrasi

  Yeterli ornek birikince `measure_edge` gercek maliyetle
  calistirilabilir ve uzatilmis seans sorusu CEVAPLANABILIR hale gelir.

BU BIR ISLEM KARARI DEGIL OLCUM ALTYAPISIDIR.

Kullanim (crontab, gun icinde 15 dakikada bir):
    */15 * * * *  cd /opt/ruki && .venv/bin/ruki collect_spreads
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

log = logging.getLogger("spreads")
ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data" / "spreads.jsonl"

# Sinif basina temsilci semboller. Hepsini yoklamak gereksiz: ayni
# sinifin spread profili benzer ve amac SINIF karsilastirmasi.
VARSAYILAN = [
    "AAPL", "MSFT", "NVDA", "CRM", "TJX", "SPG", "CMCSA",   # hisse
    "US500", "US100", "DE40",                                # endeks
    "EURUSD", "GBPUSD",                                      # forex
    "GOLD", "OIL_CRUDE",                                     # emtia
    "BTCUSD", "ETHUSD",                                      # kripto
]


def main() -> int:
    parser = argparse.ArgumentParser(description="Anlik spread ornegi topla")
    parser.add_argument("--tickers", help="virgullu; verilmezse temsilci liste")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--sleep", type=float, default=0.15)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env", override=False)

    from src.config.schema import Environment
    from src.execution.capital_com import CapitalComBroker

    epics = (
        [t.strip() for t in args.tickers.split(",")] if args.tickers else VARSAYILAN
    )

    broker = CapitalComBroker(
        environment=Environment.DEMO,
        api_key=os.environ.get("CAPITAL_API_KEY", ""),
        identifier=os.environ.get("CAPITAL_IDENTIFIER", ""),
        password=os.environ.get("CAPITAL_PASSWORD", ""),
    )
    broker.connect()

    now = datetime.now(timezone.utc)
    satirlar = []
    for epic in epics:
        try:
            d = broker._request("GET", f"/api/v1/markets/{epic}").json() or {}
        except Exception as exc:  # noqa: BLE001 — tek sembol tum isi dusurmez
            log.debug("%s alinamadi: %s", epic, exc)
            continue
        snap = d.get("snapshot", {})
        bid, ask = snap.get("bid"), snap.get("offer")
        if bid is None or ask is None or bid <= 0:
            continue
        orta = (bid + ask) / 2
        satirlar.append({
            "ts": now.isoformat(),
            "saat_utc": now.hour,
            "epic": epic,
            "bid": bid,
            "ask": ask,
            "spread_pct": (ask - bid) / orta if orta else None,
            # Durum KAYDEDILIR: kapali piyasada gorulen spread, acik
            # piyasadakiyle ayni sey degildir ve karistirilirsa olcum
            # sistematik olarak yanlis cikar.
            "durum": snap.get("marketStatus"),
        })
        time.sleep(args.sleep)

    if not satirlar:
        log.warning("hicbir kotasyon alinamadi")
        return 1

    with args.output.open("a", encoding="utf-8") as fh:
        for s in satirlar:
            fh.write(json.dumps(s) + "\n")

    acik = [s for s in satirlar if s["durum"] == "TRADEABLE"]
    log.info(
        "%d ornek yazildi (%d islem gorebilir durumda), saat %02d UTC",
        len(satirlar), len(acik), now.hour,
    )
    if acik:
        for s in sorted(acik, key=lambda x: x["spread_pct"])[:4]:
            log.info("  %-10s %%%.4f", s["epic"], s["spread_pct"] * 100)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
