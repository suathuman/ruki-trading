#!/usr/bin/env python
"""SC 13D / 13G — BUYUK PAY ALIMI BILDIRIMLERI (YENI VERI EKSENI).

NEDEN BU KAYNAK (2026-09-15):
  Bir milyar kurgu tarandi ve yeni sinyal cikmadi. Kontrol deneyi
  sebebini olctu: sinyalin kasitli yok edildigi kopyadan cikan en iyi
  skor (3.40), gercek veriden cikandan (3.25) daha yuksekti. Yani
  tarama sayisini artirmak yeni bilgi degil, daha buyuk bir arama
  golgesi uretiyor.

  Bagimsiz sinyal sayisi TARAMA ile degil BAGIMSIZ VERI KAYNAGI ile
  artar. Elimizdeki alti kaynagin hicbiri su soruyu yanitlamiyordu:
  "bu sirkette birileri KONTROL almaya mi calisiyor?"

NE OLCER:
  13D: bir yatirimcinin %5 ustu pay aldigini ve AKTIF niyeti oldugunu
       bildirir (yonetimi degistirmek, satisi zorlamak).
  13G: ayni esik, ama PASIF niyet (endeks fonu, uzun vadeli tutucu).

  Ayrim onemlidir ve tam da bu yuzden iki ayri sinyal adayidir:
  13D bir MUDAHALE sinyali, 13G bir BIRIKIM sinyalidir.

NEDEN ONCEKI KAYNAKLARDAN BAGIMSIZ:
  - Form 4'ten farkli: ICERIDEN degil, DISARIDAN bir alici.
  - 13F'ten farkli: 13F ceyrek sonunu 45 gun gecikmeyle bildirir ve
    her pozisyonu kapsar; 13D/G esigi GECTIGI GUN, 10 gun icinde
    bildirilir. Hem daha hizli hem daha secici.
  - Fiyattan bagimsiz: bir kisinin sermaye taahhudu, grafikte
    gorunmeyen bir karardir.

KAYNAK: SEC ceyreklik tam dizin (form.idx). Tek dosyada o ceyregin
TUM dosyalamalari var; tur sutunundan SC 13D/G suzulur. Boylece 35
ceyrek icin 35 istek yeter — belge belge cekmeye gerek yok.

ILERI BAKIS: dizin DOSYALAMA tarihini verir, islem tarihini degil.
Olcumde kullanilmasi gereken tarih budur; piyasa bilgiyi ancak
dosyalandiginda gorur.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import logging
import sys
import time
from collections import defaultdict
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

log = logging.getLogger("13dg")
ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data" / "filings_13dg.json"
AJAN = os.environ.get("EDGAR_USER_AGENT", "Ruki Research kontakt@example.com")

_TURLER = ("SC 13D", "SC 13G", "SCHEDULE 13D", "SCHEDULE 13G")
_SATIR = re.compile(r"\s(\d{1,10})\s+(\d{4}-\d{2}-\d{2})\s+edgar/data/")


def main() -> int:
    ap = argparse.ArgumentParser(description="SC 13D/13G dosyalamalari")
    ap.add_argument("--start-year", type=int, default=2018)
    ap.add_argument("--end-year", type=int, default=date.today().year)
    ap.add_argument("--output", type=Path, default=OUTPUT)
    ap.add_argument("--sleep", type=float, default=0.25)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    import requests

    from src.data.universe import Universe

    evren = set(Universe.from_yaml().tickers)

    # CIK -> ticker eslemesi. Dizin sirket ADI ve CIK verir; ticker
    # vermez. Eslemeyi SEC'in kendi dosyasindan kurmak, sirket adini
    # metin olarak eslemeye calismaktan (ve sessizce yanlis eslemekten)
    # cok daha guvenlidir.
    s = requests.Session()
    s.headers["User-Agent"] = AJAN
    r = s.get("https://www.sec.gov/files/company_tickers.json", timeout=30)
    r.raise_for_status()
    cik2tic: dict[int, str] = {}
    for kayit in r.json().values():
        t = kayit["ticker"].replace(".", "-").upper()
        if t in evren:
            cik2tic[int(kayit["cik_str"])] = t
    log.info("evrendeki %d sembol icin CIK eslemesi kuruldu", len(cik2tic))

    # ─── MEVCUT VERIYI OKU: BIRLESTIR, UZERINE YAZMA ───────────────
    # `download_insider.py` bir kez uzerine yazdi ve 246.622 kayit yok
    # oldu. Ayni hata burada tekrarlanmaz.
    mevcut: dict[str, dict[str, list[str]]] = {}
    if args.output.exists():
        try:
            mevcut = json.loads(args.output.read_text())
        except (OSError, ValueError):
            mevcut = {}

    cikti: dict[str, dict[str, set]] = defaultdict(lambda: defaultdict(set))
    for tur, esleme in mevcut.items():
        for t, gunler in esleme.items():
            cikti[tur][t].update(gunler)

    toplam = 0
    for yil in range(args.start_year, args.end_year + 1):
        for ceyrek in (1, 2, 3, 4):
            url = (f"https://www.sec.gov/Archives/edgar/full-index/"
                   f"{yil}/QTR{ceyrek}/form.idx")
            try:
                resp = s.get(url, timeout=60)
            except Exception as exc:  # noqa: BLE001 — tek ceyrek tum isi dusurmez
                log.warning("%d QTR%d alinamadi: %s", yil, ceyrek, exc)
                continue
            if resp.status_code != 200:
                log.info("  %d QTR%d yok (HTTP %d)", yil, ceyrek, resp.status_code)
                time.sleep(args.sleep)
                continue

            bulunan = 0
            for satir in resp.text.splitlines():
                # ─── IKI FARKLI ETIKET, AYNI BELGE ──────────────────
                # SEC form etiketini bir noktada "SC 13D"den
                # "SCHEDULE 13D"ye cevirdi. Yalnizca eskisini aramak,
                # 2025 ve sonrasinda SIFIR bildirim bulmaya yol acti —
                # hata firlatmadan. Veri kaynagi degismedi, ADI degisti.
                if not satir.startswith(_TURLER):
                    continue
                # SUTUN KONUMU VARSAYILMAZ, DESENE BAGLANIR.
                #
                # Ilk surum sabit sutun genisligi varsaydi (74:86) ve
                # SIFIR bildirim buldu — hata firlatmadan, sessizce.
                # Sirket adi sutunu dosyadan dosyaya kayabiliyor.
                #
                # Dosya yolu ("edgar/data/...") satirin sonunda kesin
                # olarak bulunur; CIK ve tarih ondan hemen once gelir.
                # Bu uc alani birlikte yakalamak, kaymadan etkilenmez.
                tur = satir[:12].strip()
                m = _SATIR.search(satir)
                if m is None:
                    continue
                cik, gun = int(m.group(1)), m.group(2)
                t = cik2tic.get(cik)
                if t is None:
                    continue
                kok = "13D" if "13D" in tur else "13G"
                cikti[kok][t].add(gun)
                bulunan += 1
            toplam += bulunan
            log.info("  %d QTR%d: %d bildirim", yil, ceyrek, bulunan)
            time.sleep(args.sleep)

    yaz = {tur: {t: sorted(g) for t, g in sorted(esl.items())}
           for tur, esl in cikti.items()}
    args.output.write_text(json.dumps(yaz, indent=0, sort_keys=True))

    print()
    print("=" * 62)
    for tur in sorted(yaz):
        n = sum(len(v) for v in yaz[tur].values())
        print(f"  SC {tur:<6} {n:>7,} bildirim, {len(yaz[tur]):>4} sembol")
    print(f"  bu calistirmada eklenen: {toplam:,}")
    print(f"  yazildi: {args.output}")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
