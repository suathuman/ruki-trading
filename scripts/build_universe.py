#!/usr/bin/env python
"""config/universe.yaml'i OLCULEN girdilerden kurar.

NEDEN BETIK, ELLE DEGIL:
  Evren uc ayri kosulun KESISIMIDIR ve ucu de olculur:

    1. yeterli gecmis   — en az 220 gunluk mum (gostergelerin isinmasi)
    2. brokerda var     — Capital.com'da islem gorebilir epic
    3. sektoru bilinir  — `max_positions_per_sector` o bilgiyi kullanir

  Ucunu elle kesistirmek hata davetidir ve hata SESSIZ olur: eksik
  kalan sembol sinyal uretir ama emir gonderemez, ya da sektorsuz
  kalir ve tum genislemeyi tek sektor limitine kilitler.

OLCULEN DURUM (2026-09-14):
    genis aday listesi            1.119
    yeterli gecmisi olan          1.279 (DB'de)
    brokerda islem gorebilen        638  (%57)
    sektoru bilinen                 ~?   (fetch_sectors.py)

SEKTORSUZ SEMBOL ALINMAZ:
  Onlari "other" gibi bir torbaya atmak, `max_positions_per_sector`
  kuralini o torbadaki YUZLERCE sembole tek limit olarak uygular ve
  genisletmenin amacini yok eder. Sektoru bilinmiyorsa sembol disarida
  kalir — eksik veriyle dogru kural uygulanamaz.

Kullanim:
    ruki build_universe --tradable data/tradable.json
    ruki build_universe --dry-run
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import yaml  # noqa: E402

log = logging.getLogger("build_universe")
ROOT = Path(__file__).resolve().parents[1]
UNIVERSE = ROOT / "config" / "universe.yaml"
SECTORS = ROOT / "data" / "sectors.json"

BASLIK = """\
# Ruki islem evreni — `scripts/build_universe.py` TARAFINDAN URETILIR.
#
# ELLE DUZENLEMEYIN. Bu dosya uc olculen kosulun kesisimidir:
#   1. en az 220 gunluk mum          (gostergelerin isinmasi)
#   2. Capital.com'da islem gorur    (epic cozulmus)
#   3. sektoru bilinir               (max_positions_per_sector girdisi)
#
# Sektoru bilinmeyen sembol ALINMAZ: "other" gibi bir torba,
# sektor limitini yuzlerce sembole tek limit olarak uygular ve
# genisletmenin amacini yok eder.
#
# Yeniden uretmek icin:
#     ruki fetch_sectors --tickers-file data/tradable.json
#     ruki build_universe
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="Evren dosyasi uret")
    parser.add_argument("--tradable", type=Path, required=True,
                        help="islem gorebilen semboller (JSON liste)")
    parser.add_argument("--sectors", type=Path, default=SECTORS)
    parser.add_argument("--output", type=Path, default=UNIVERSE)
    parser.add_argument("--min-per-sector", type=int, default=3,
                        help="bu kadar sembolu olmayan sektor ALINMAZ")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    tradable = set(json.loads(args.tradable.read_text()))
    if not args.sectors.exists():
        log.error("sektor dosyasi yok: %s — once `ruki fetch_sectors`", args.sectors)
        return 1
    sectors: dict[str, str] = json.loads(args.sectors.read_text())

    mevcut = yaml.safe_load(args.output.read_text()) or {}
    benchmarks = mevcut.get("benchmarks") or []
    onceki = {t for v in (mevcut.get("sectors") or {}).values() for t in v}

    gruplar: dict[str, list[str]] = defaultdict(list)
    sektorsuz: list[str] = []
    for t in sorted(tradable):
        s = sectors.get(t)
        if s:
            gruplar[s].append(t)
        else:
            sektorsuz.append(t)

    # ─── COK KUCUK SEKTOR ALINMAZ ─────────────────────────────────
    # Tek sembollu bir sektor, `max_positions_per_sector` acisindan
    # anlamsizdir ve cesitlendirme iddiasi tasimaz.
    elenen_sektor = {s: v for s, v in gruplar.items() if len(v) < args.min_per_sector}
    gruplar = {s: v for s, v in gruplar.items() if len(v) >= args.min_per_sector}

    toplam = sum(len(v) for v in gruplar.values())
    print()
    print("=" * 60)
    print(f"  {'sektor':<26}{'sembol':>8}")
    print("  " + "-" * 56)
    for s, v in sorted(gruplar.items(), key=lambda kv: -len(kv[1])):
        print(f"  {s:<26}{len(v):>8}")
    print("  " + "-" * 56)
    print(f"  {'TOPLAM':<26}{toplam:>8}")
    print()
    print(f"  onceki evren               {len(onceki):>8}")
    print(f"  islem gorebilen aday       {len(tradable):>8}")
    print(f"  sektoru bilinmeyen (elendi){len(sektorsuz):>8}")
    if elenen_sektor:
        print(f"  kucuk sektor (elendi)      "
              f"{sum(len(v) for v in elenen_sektor.values()):>8}  {sorted(elenen_sektor)}")
    print(f"  DUSEN (eski evrende vardi) {len(onceki - tradable):>8}")
    print("=" * 60)

    if args.dry_run:
        print("\n  --dry-run: dosya YAZILMADI")
        return 0

    govde = yaml.safe_dump(
        {"benchmarks": benchmarks, "sectors": {s: sorted(v) for s, v in sorted(gruplar.items())}},
        allow_unicode=True, sort_keys=False, default_flow_style=False, width=88,
    )
    args.output.write_text(BASLIK + "\n" + govde)
    print(f"\n  yazildi: {args.output}  ({toplam} sembol, {len(gruplar)} sektor)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
