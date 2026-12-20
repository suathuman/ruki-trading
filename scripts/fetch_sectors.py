#!/usr/bin/env python
"""Sembol -> sektor eslemesi.

NEDEN GEREKLI:
  `config/universe.yaml` sembolleri SEKTORE gore tutar ve risk motoru
  `max_positions_per_sector` kuralini o bilgiden uygular.

  Evren genisletilirken bu kolayca atlanir ve sonucu sessizdir: yeni
  semboller sektorsuz (ya da tek bir torbada) eklenirse, "ayni sektorde
  en fazla N pozisyon" kurali TUM GENISLEMEYI N pozisyona kilitler.
  Yani evren buyur, sistem ayni sayida islem acar ve genisletme bosa
  gider — kimse de bunu fark etmez.

KAYNAK: yfinance `Ticker.info` icindeki `sector`. Sembol basina bir
istek; yavastir ama BIR KEZ calisir ve sonuc dosyaya yazilir.

Kullanim:
    ruki fetch_sectors --tickers-file data/tradable.json
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

log = logging.getLogger("sectors")
ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data" / "sectors.json"

# yfinance sektor adlari -> projenin kendi adlari (universe.yaml).
# Esleme TEK YERDE tutulur; iki ayri isimlendirme sessizce ayrisirsa
# yeni semboller var olmayan bir sektore duser ve limit uygulanmaz.
ESLEME = {
    "Technology": "technology",
    "Communication Services": "communication",
    "Consumer Cyclical": "consumer_discretionary",
    "Consumer Defensive": "consumer_staples",
    "Healthcare": "healthcare",
    "Financial Services": "financials",
    "Industrials": "industrials",
    "Energy": "energy",
    "Basic Materials": "materials",
    "Utilities": "utilities",
    "Real Estate": "real_estate",
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Sembol -> sektor")
    parser.add_argument("--tickers-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--sleep", type=float, default=0.25)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    import yfinance as yf

    tickers = json.loads(args.tickers_file.read_text())
    # MEVCUT SONUCLARI KORU: betik yarida kesilirse bastan baslamasin.
    mevcut: dict[str, str] = {}
    if args.output.exists():
        try:
            mevcut = json.loads(args.output.read_text())
        except Exception:  # noqa: BLE001
            mevcut = {}

    kalan = [t for t in tickers if t not in mevcut]
    log.info("%d sembol, %d zaten var, %d cekilecek", len(tickers), len(mevcut), len(kalan))

    bilinmeyen: set[str] = set()
    for i, t in enumerate(kalan, 1):
        try:
            ham = (yf.Ticker(t).info or {}).get("sector")
        except Exception as exc:  # noqa: BLE001 — tek sembol tum isi dusurmez
            log.debug("%s sektoru alinamadi: %s", t, exc)
            ham = None
        if ham:
            eslesen = ESLEME.get(ham)
            if eslesen:
                mevcut[t] = eslesen
            else:
                # BILINMEYEN SEKTOR UYDURULMAZ. Sessizce "other"a
                # atmak, o sembolleri tek bir torbada toplayip sektor
                # limitini yanlis uygulamak olurdu.
                bilinmeyen.add(ham)
        if i % 50 == 0:
            args.output.write_text(json.dumps(mevcut, indent=0, sort_keys=True))
            log.info("  %d/%d — %d eslesti", i, len(kalan), len(mevcut))
        time.sleep(args.sleep)

    args.output.write_text(json.dumps(mevcut, indent=0, sort_keys=True))

    from collections import Counter
    dagilim = Counter(mevcut.values())
    print()
    print("=" * 56)
    print(f"  eslesen  : {len(mevcut):>5} / {len(tickers)}")
    print(f"  eslesmeyen: {len(tickers) - len(mevcut):>4}")
    if bilinmeyen:
        print(f"  BILINMEYEN sektor adlari: {sorted(bilinmeyen)}")
    print()
    for s, n in sorted(dagilim.items(), key=lambda kv: -kv[1]):
        print(f"  {s:<26} {n:>4}")
    print("=" * 56)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
