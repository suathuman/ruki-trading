#!/usr/bin/env python
"""SEC toplu Form 345 veri setinden iceriden islemleri indirir.

NEDEN TOPLU VERI SETI:
  Form 4'leri tek tek cekmek mumkundur (src/data/insider.py o yolu da
  destekler) ama 2.700 sirket x 8 yil ~ 500.000 dosyalama eder ve
  saniyede 8 istek limitiyle 17 SAAT surer.

  SEC ayni veriyi CEYREKLIK TOPLU dosya olarak yayinlar: ceyrek basina
  ~12 MB, tum sirketler dahil. 8 yil = 32 dosya = ~6 dakika.

  Bu yalnizca hiz farki degil: toplu veri seti SEC'in kendi
  ayristirmasidir, yani belge bicimi degisikliklerinden etkilenmez.

YALNIZCA ALIMLAR TOPLANIR (kod P):
  Satislar sinyal tasimaz — cesitlendirme, vergi, opsiyon vadesi gibi
  sirketle ilgisiz onlarca sebebi vardir. Detay: src/data/insider.py.

Kullanim:
    ruki download_insider --start-year 2018
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import logging
import sys
import zipfile
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

log = logging.getLogger("insider")
OUTPUT = Path(__file__).resolve().parents[1] / "data" / "insider_buys.json"
DATASET_URL = (
    "https://www.sec.gov/files/structureddata/data/"
    "insider-transactions-data-sets/{quarter}_form345.zip"
)


def _parse_date(raw: str) -> date | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def _float(raw: str) -> float:
    try:
        return float((raw or "").strip())
    except ValueError:
        return 0.0


def _read_tsv(archive: zipfile.ZipFile, name: str) -> list[dict]:
    with archive.open(name) as handle:
        text = io.TextIOWrapper(handle, encoding="utf-8", errors="replace")
        return list(csv.DictReader(text, delimiter="\t"))


def process_quarter(content: bytes, quarter: str) -> list[dict]:
    """Bir ceyregin zip'inden acik piyasa ALIMLARINI cikarir."""
    rows: list[dict] = []
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        names = set(archive.namelist())
        if not {"SUBMISSION.tsv", "NONDERIV_TRANS.tsv", "REPORTINGOWNER.tsv"} <= names:
            log.warning("%s: beklenen dosyalar yok", quarter)
            return rows

        submissions = {
            r["ACCESSION_NUMBER"]: r for r in _read_tsv(archive, "SUBMISSION.tsv")
        }
        owners: dict[str, dict] = {}
        for r in _read_tsv(archive, "REPORTINGOWNER.tsv"):
            owners.setdefault(r["ACCESSION_NUMBER"], r)

        for txn in _read_tsv(archive, "NONDERIV_TRANS.tsv"):
            # YALNIZCA acik piyasa alimi. Odul (A), opsiyon kullanimi (M),
            # vergi kesintisi (F) fiyat karari icermez.
            if (txn.get("TRANS_CODE") or "").strip().upper() != "P":
                continue
            # Edinim mi elden cikarma mi (A = acquired).
            if (txn.get("TRANS_ACQUIRED_DISP_CD") or "").strip().upper() != "A":
                continue

            accession = txn["ACCESSION_NUMBER"]
            submission = submissions.get(accession)
            if not submission:
                continue
            ticker = (submission.get("ISSUERTRADINGSYMBOL") or "").strip().upper()
            if not ticker or ticker in ("NONE", "N/A"):
                continue

            filed = _parse_date(submission.get("FILING_DATE", ""))
            traded = _parse_date(txn.get("TRANS_DATE", ""))
            if filed is None or traded is None:
                continue

            shares = _float(txn.get("TRANS_SHARES", ""))
            price = _float(txn.get("TRANS_PRICEPERSHARE", ""))
            if shares <= 0 or price <= 0:
                continue

            owner = owners.get(accession, {})
            relationship = (owner.get("RPTOWNER_RELATIONSHIP") or "").lower()
            title = (owner.get("RPTOWNER_TITLE") or "").strip()

            rows.append({
                "ticker": ticker,
                "insider": (owner.get("RPTOWNERNAME") or "").strip(),
                "title": title,
                "is_director": "director" in relationship,
                "is_officer": "officer" in relationship,
                "is_ten_pct": "tenpercentowner" in relationship,
                "trans_date": traded.isoformat(),
                # ISLEM tarihi degil SUNULMA tarihi belirleyicidir:
                # piyasa bilgiyi ancak sunuldugunda gorur.
                "filed_date": filed.isoformat(),
                "shares": shares,
                "price": price,
                "value_usd": round(shares * price, 2),
                "shares_after": _float(txn.get("SHRS_OWND_FOLWNG_TRANS", "")),
            })
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="Iceriden alim verisi indir")
    parser.add_argument("--start-year", type=int, default=2018)
    parser.add_argument("--end-year", type=int, default=2026)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    import os

    import requests

    user_agent = os.environ.get("EDGAR_USER_AGENT", "")
    if "@" not in user_agent:
        print("EDGAR_USER_AGENT tanimli degil veya e-posta icermiyor.")
        print("SEC bunu zorunlu kilar; kimliksiz erisim engellenir.")
        return 1

    session = requests.Session()
    all_rows: list[dict] = []
    quarters_ok = 0

    for year in range(args.start_year, args.end_year + 1):
        for q in (1, 2, 3, 4):
            quarter = f"{year}q{q}"
            url = DATASET_URL.format(quarter=quarter)
            try:
                resp = session.get(url, headers={"User-Agent": user_agent}, timeout=120)
            except Exception as exc:  # noqa: BLE001
                log.warning("%s alinamadi: %s", quarter, exc)
                continue
            if resp.status_code != 200:
                # Gelecek ceyrekler henuz yayinlanmamistir — normal.
                log.info("%s yok (HTTP %s)", quarter, resp.status_code)
                continue

            rows = process_quarter(resp.content, quarter)
            all_rows.extend(rows)
            quarters_ok += 1
            log.info("  %s: %d alim (toplam %d)", quarter, len(rows), len(all_rows))

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(all_rows), encoding="utf-8")

    tickers = {r["ticker"] for r in all_rows}
    senior = sum(
        1 for r in all_rows
        if any(k in r["title"].lower() for k in ("chief executive", "ceo", "chief financial", "cfo", "president"))
    )
    values = sorted(r["value_usd"] for r in all_rows)

    print()
    print("=" * 68)
    print("ICERIDEN ALIMLAR (acik piyasa, kod P)")
    print("=" * 68)
    print(f"  ceyrek           : {quarters_ok}")
    print(f"  toplam alim      : {len(all_rows):,}")
    print(f"  essiz sirket     : {len(tickers):,}")
    print(f"  ust duzey alim   : {senior:,}")
    if values:
        mid = values[len(values) // 2]
        print(f"  medyan tutar     : {mid:,.0f} $")
        print(f"  toplam tutar     : {sum(values):,.0f} $")
    print()
    print(f"  yazildi: {args.output}")
    print("=" * 68)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
