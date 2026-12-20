#!/usr/bin/env python
"""SEC 13F toplu veri setinden kurumsal pozisyonlari indirir.

Iki sinyal icin veri uretir:
  1. kurumsal birikim   — fon sayisi + hisse sayisi degisimi
  2. kurumsal opsiyon   — 13F'in PUTCALL alanindan call/put dengesi

BOYUT: her ceyrek ~90 MB zip, icindeki INFOTABLE ~350 MB ve 3,4 milyon
satir. Bellege tamamen alinmaz; satir satir okunup EVRENIMIZE ait
CUSIP'lere indirgenir.

URL BICIMI MART 2024'TE DEGISTI:
    2023q4_form13f.zip                      (eski)
    01jun2025-31aug2025_form13f.zip         (yeni)
Betik ikisini de dener.

Kullanim:
    ruki download_13f --start-year 2021
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import logging
import sys
import zipfile
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from src.data.institutional import (  # noqa: E402
    DATASET_BASE, is_equity_class, normalise_name,
)

log = logging.getLogger("13f")
DATA = Path(__file__).resolve().parents[1] / "data"
OUTPUT = DATA / "institutional.json"

MONTH_ABBR = ["jan", "feb", "mar", "apr", "may", "jun",
              "jul", "aug", "sep", "oct", "nov", "dec"]


# Yeni bicimdeki pencereler TAKVIM CEYREGI DEGILDIR — bir ay kaymistir.
# SEC'in kendi aciklamasi: "veri setleri Subat, Mayis, Agustos ve Kasim
# aylarinin bitiminden sonra, onceki UC AY icin uretilir."
#
# Yani pencereler: Ara-Sub, Mar-May, Haz-Agu, Eyl-Kas.
# Takvim ceyregi (Oca-Mar, Nis-Haz, ...) uretmek 404 verir.
SHIFTED_WINDOWS = [
    (12, 2),   # Aralik (onceki yil) - Subat
    (3, 5),    # Mart - Mayis
    (6, 8),    # Haziran - Agustos
    (9, 11),   # Eylul - Kasim
]

DAYS_IN_MONTH = {1: 31, 2: 28, 3: 31, 4: 30, 5: 31, 6: 30,
                 7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31}


def quarter_urls(year: int, quarter: int) -> list[str]:
    """Bir ceyrek icin denenecek URL'ler.

    Iki bicim de denenir cunku SEC Mart 2024'te degistirdi:
        2023q4_form13f.zip                 (eski, takvim ceyregi)
        01jun2025-31aug2025_form13f.zip    (yeni, bir ay kaymis)
    """
    urls = [f"{DATASET_BASE}/{year}q{quarter}_form13f.zip"]

    start_month, end_month = SHIFTED_WINDOWS[quarter - 1]
    start_year = year - 1 if start_month == 12 else year
    last_day = DAYS_IN_MONTH[end_month]
    if end_month == 2 and year % 4 == 0:
        last_day = 29

    tag = (
        f"01{MONTH_ABBR[start_month - 1]}{start_year}-"
        f"{last_day}{MONTH_ABBR[end_month - 1]}{year}"
    )
    urls.append(f"{DATASET_BASE}/{tag}_form13f.zip")
    return urls


def _parse_date(raw: str) -> date | None:
    raw = (raw or "").strip()
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def _member(archive: zipfile.ZipFile, name: str) -> str | None:
    """Zip icinde adi `name` ile biten dosyayi bulur (klasorlu olabilir)."""
    for entry in archive.namelist():
        if entry.endswith(name):
            return entry
    return None


def process(
    content: bytes, issuer_index: dict, wanted: set[str] | None,
    holder_counts: dict | None = None,
) -> dict:
    """Bir ceyregin zip'ini isler.

    Args:
        issuer_index: normalize ad -> CUSIP kumesi (yerinde guncellenir)
        wanted: yalnizca bu CUSIP'ler toplanir; None ise yalnizca
            issuer_index kurulur (kesif gecisi).
        holder_counts: kesif gecisinde CUSIP basina fon sayisi
            (belirsizlik cozumunde ana hisse sinifini secmek icin).
    """
    result = {
        "holders": defaultdict(int), "shares": defaultdict(float),
        "value": defaultdict(float), "puts": defaultdict(float),
        "calls": defaultdict(float), "period_end": None, "filed_date": None,
    }

    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        submission_name = _member(archive, "SUBMISSION.tsv")
        infotable_name = _member(archive, "INFOTABLE.tsv")
        if not submission_name or not infotable_name:
            log.warning("beklenen dosyalar yok")
            return result

        periods: list[date] = []
        filings: list[date] = []
        with archive.open(submission_name) as handle:
            for row in csv.DictReader(
                io.TextIOWrapper(handle, encoding="utf-8", errors="replace"),
                delimiter="\t",
            ):
                period = _parse_date(row.get("PERIODOFREPORT", ""))
                filed = _parse_date(row.get("FILING_DATE", ""))
                if period:
                    periods.append(period)
                if filed:
                    filings.append(filed)

        if periods:
            result["period_end"] = max(set(periods), key=periods.count)
        if filings:
            # MEDYAN sunum tarihi: verinin pratikte bilinebilir oldugu an.
            # En erken sunumu kullanmak, tek bir erken fonun bilgisini
            # tum piyasaya atfetmek olurdu.
            filings.sort()
            result["filed_date"] = filings[len(filings) // 2]

        # Ayni fon ayni CUSIP'i birden cok satirda bildirebilir; fon
        # sayisi icin (CUSIP, accession) tekillestirilir.
        seen_pairs: set[tuple[str, str]] = set()

        with archive.open(infotable_name) as handle:
            reader = csv.DictReader(
                io.TextIOWrapper(handle, encoding="utf-8", errors="replace"),
                delimiter="\t",
            )
            for row in reader:
                cusip = (row.get("CUSIP") or "").strip().upper()
                if not cusip:
                    continue

                if wanted is None:
                    # HISSE OLMAYAN kayitlar (tahvil, imtiyazli, warrant)
                    # indekse GIRMEZ. Girerlerse ayni sirket adi birden
                    # fazla CUSIP'e eslesir, belirsiz sayilir ve atilir.
                    if not is_equity_class(row.get("TITLEOFCLASS", "")):
                        continue
                    key = normalise_name(row.get("NAMEOFISSUER", ""))
                    if key:
                        issuer_index.setdefault(key, set()).add(cusip)
                    if holder_counts is not None:
                        pair = (cusip, row.get("ACCESSION_NUMBER", ""))
                        if pair not in seen_pairs:
                            seen_pairs.add(pair)
                            holder_counts[cusip] = holder_counts.get(cusip, 0) + 1
                    continue

                if cusip not in wanted:
                    continue

                put_call = (row.get("PUTCALL") or "").strip().upper()
                try:
                    shares = float(row.get("SSHPRNAMT") or 0)
                    value = float(row.get("VALUE") or 0)
                except ValueError:
                    continue

                if put_call == "PUT":
                    result["puts"][cusip] += shares
                elif put_call == "CALL":
                    result["calls"][cusip] += shares
                else:
                    result["shares"][cusip] += shares
                    result["value"][cusip] += value
                    pair = (cusip, row.get("ACCESSION_NUMBER", ""))
                    if pair not in seen_pairs:
                        seen_pairs.add(pair)
                        result["holders"][cusip] += 1
    return result


def main() -> int:  # noqa: C901
    parser = argparse.ArgumentParser(description="13F kurumsal pozisyon indir")
    parser.add_argument("--start-year", type=int, default=2021)
    parser.add_argument("--end-year", type=int, default=2026)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    import os

    import requests

    user_agent = os.environ.get("EDGAR_USER_AGENT", "")
    if "@" not in user_agent:
        print("EDGAR_USER_AGENT tanimli degil veya e-posta icermiyor.")
        return 1

    universe_file = DATA / "expanded_universe.json"
    if not universe_file.exists():
        print("Once calistirin: ruki expand_universe")
        return 1
    universe = json.loads(universe_file.read_text())

    session = requests.Session()
    headers = {"User-Agent": user_agent}

    def fetch(year: int, quarter: int) -> bytes | None:
        for url in quarter_urls(year, quarter):
            try:
                resp = session.get(url, headers=headers, timeout=300)
            except Exception as exc:  # noqa: BLE001
                log.debug("%s alinamadi: %s", url, exc)
                continue
            if resp.status_code == 200:
                return resp.content
        return None

    # --- 1. KESIF GECISI: ad -> CUSIP indeksi -------------------------
    log.info("kesif gecisi: CUSIP eslemesi kuruluyor...")
    issuer_index: dict[str, set[str]] = {}
    holder_counts: dict[str, int] = {}
    discovery = fetch(args.end_year - 1, 2) or fetch(args.end_year - 2, 2)
    if discovery is None:
        print("Kesif icin 13F veri seti alinamadi.")
        return 1
    process(discovery, issuer_index, wanted=None, holder_counts=holder_counts)
    log.info("  %d essiz ihracci adi, %d CUSIP", len(issuer_index), len(holder_counts))

    # SEC sirket adlari.
    resp = session.get(
        "https://www.sec.gov/files/company_tickers_exchange.json",
        headers=headers, timeout=60,
    )
    payload = resp.json()
    fields = payload["fields"]
    name_i, ticker_i = fields.index("name"), fields.index("ticker")
    company_names = {
        row[ticker_i]: row[name_i]
        for row in payload["data"]
        if row[ticker_i] in universe
    }

    from src.data.institutional import build_cusip_map

    cusip_map = build_cusip_map(issuer_index, company_names, holder_counts)
    wanted = set(cusip_map.values())
    log.info("  %d/%d sembol eslendi", len(cusip_map), len(universe))

    # --- 2. TOPLAMA GECISI --------------------------------------------
    snapshots = []
    for year in range(args.start_year, args.end_year + 1):
        for quarter in (1, 2, 3, 4):
            content = fetch(year, quarter)
            if content is None:
                continue
            data = process(content, issuer_index, wanted)
            if not data["period_end"] or not data["filed_date"]:
                continue
            snapshots.append({
                "period_end": data["period_end"].isoformat(),
                "filed_date": data["filed_date"].isoformat(),
                "holders": dict(data["holders"]),
                "shares": dict(data["shares"]),
                "puts": dict(data["puts"]),
                "calls": dict(data["calls"]),
            })
            log.info(
                "  %dq%d: %s sunum, %d CUSIP, %d opsiyon pozisyonu",
                year, quarter, data["filed_date"],
                len(data["holders"]),
                len(data["puts"]) + len(data["calls"]),
            )

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({
        "cusip_map": cusip_map, "snapshots": snapshots,
    }), encoding="utf-8")

    print()
    print("=" * 68)
    print("13F KURUMSAL POZISYONLAR")
    print("=" * 68)
    print(f"  eslenen sembol   : {len(cusip_map):,} / {len(universe):,}")
    print(f"  ceyrek           : {len(snapshots)}")
    if snapshots:
        print(f"  donem            : {snapshots[0]['period_end']} -> "
              f"{snapshots[-1]['period_end']}")
        total_holders = sum(sum(s["holders"].values()) for s in snapshots)
        print(f"  toplam pozisyon  : {total_holders:,}")
        options = sum(len(s["puts"]) + len(s["calls"]) for s in snapshots)
        print(f"  opsiyon kaydi    : {options:,}")
    print()
    print(f"  yazildi: {args.output}")
    print("=" * 68)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
