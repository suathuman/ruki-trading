#!/usr/bin/env python
"""SON GUNLERIN Form 4 dosyalamalari — canli besleme.

NEDEN AYRI BIR BETIK (download_insider.py varken):

  `download_insider.py` SEC'in CEYREKLIK TOPLU veri setini kullanir.
  O set 8 yillik gecmisi dakikalar icinde verir ve OLCUM icin dogru
  kaynaktir. Ama YAYINLANMASI GECIKIR.

  Olculdu (2026-09-14): en yeni toplu dosya 2026q1, yani veri 167 GUN
  geride. 2026q2 ve 2026q3 icin SEC HTTP 404 donuyor — henuz
  yayinlanmamislar.

  `insider_cluster` stratejisi son 5 gunun dosyalamasini ister. Toplu
  kaynakla o kosul CANLIDA ASLA saglanamaz; strateji olculebilir ama
  islem yapamaz. Bu tam olarak bu projenin tekrar tekrar yasadigi
  "sistem acik gorunuyor, hicbir sey yapmiyor" arizasidir — ve bu kez
  ONCEDEN yakalandi.

  Bu betik bosluğu doldurur: SEC GUNLUK DIZINI son dosyalamalari
  listeler ve oradan tek tek belge cekilir.

MALIYET KONTROLU:
  Gunde ~1.000 Form 4 dosyalaniyor (olculdu: 11 Eylul 895, 10 Eylul
  1.070). Hepsini cekmek gereksiz — evrenimizde ~200 sembol var.
  SEC'in `company_tickers.json` dosyasiyla CIK -> ticker eslemesi
  yapilir ve YALNIZCA evrendeki sirketlerin belgeleri indirilir.

BIRLESTIRIR, UZERINE YAZMAZ:
  `download_insider.py` ciktiyi UZERINE YAZAR ve bu, 2026-09-14'te
  somut bir veri kaybina yol acti: `--start-year 2026` ile calistirildi
  ve 246.622 kayitlik gecmis 5.583'e dustu (geri yuklendi). Bu betik
  mevcut dosyayi okur, yeni kayitlari EKLER ve tekrarlari ayiklar.

Kullanim:
    ruki download_insider_recent
    ruki download_insider_recent --days 10
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import requests  # noqa: E402

from src.data.insider import parse_form4  # noqa: E402
from src.data.universe import Universe  # noqa: E402

log = logging.getLogger("insider_recent")
ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data" / "insider_buys.json"

DAILY_INDEX = "https://www.sec.gov/Archives/edgar/daily-index/{yil}/QTR{q}/form.{gun}.idx"
TICKER_MAP = "https://www.sec.gov/files/company_tickers.json"

# SEC adil kullanim siniri saniyede 10 istek. 8 ile calisiyoruz:
# limiti zorlamak IP engeline yol acar ve o engel SAATLERCE surer.
ISTEK_ARASI = 0.125


def _session(user_agent: str) -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = user_agent
    return s


def cik_ticker_map(session: requests.Session, universe: set[str]) -> dict[str, str]:
    """CIK -> ticker, YALNIZCA evrendeki semboller icin.

    Gunluk dizin CIK tasir, ticker tasimaz. Bu esleme olmadan hangi
    dosyalamanin bizi ilgilendirdigi bilinemez ve gunde 1.000 belge
    indirmek gerekir.
    """
    resp = session.get(TICKER_MAP, timeout=60)
    resp.raise_for_status()
    out: dict[str, str] = {}
    for row in (resp.json() or {}).values():
        ticker = str(row.get("ticker", "")).upper()
        if ticker in universe:
            out[str(row.get("cik_str", "")).lstrip("0")] = ticker
    return out


def gunluk_dosyalamalar(session: requests.Session, gun: date) -> list[tuple[str, str]]:
    """O gunun Form 4 dosyalamalari: (cik, belge yolu).

    Hafta sonu ve tatilde dizin YOKTUR (HTTP 403/404) — bu bir hata
    degildir, sessizce atlanir.
    """
    q = (gun.month - 1) // 3 + 1
    url = DAILY_INDEX.format(yil=gun.year, q=q, gun=f"{gun:%Y%m%d}")
    try:
        resp = session.get(url, timeout=60)
    except Exception as exc:  # noqa: BLE001
        log.warning("%s dizini alinamadi: %s", gun, exc)
        return []
    if resp.status_code != 200:
        log.info("%s (%s): dizin yok (HTTP %s)", gun, f"{gun:%a}", resp.status_code)
        return []

    out: list[tuple[str, str]] = []
    for satir in resp.text.splitlines():
        if not satir.startswith("4 "):
            continue
        # Sabit genislikli degil, bosluk ayrilmis son alan yoldur.
        parcalar = satir.split()
        if len(parcalar) < 5:
            continue
        yol = parcalar[-1]
        # ".../data/<cik>/<accession>.txt"
        try:
            cik = yol.split("/data/")[1].split("/")[0].lstrip("0")
        except (IndexError, AttributeError):
            continue
        out.append((cik, yol))
    return out


def belge_cek(session: requests.Session, yol: str) -> str | None:
    url = f"https://www.sec.gov/Archives/{yol.lstrip('/')}"
    try:
        resp = session.get(url, timeout=60)
    except Exception as exc:  # noqa: BLE001
        log.debug("belge alinamadi (%s): %s", yol, exc)
        return None
    return resp.text if resp.status_code == 200 else None


def _xml_govdesi(ham: str) -> str | None:
    """Form 4 XML'ini .txt sarmalayicisindan cikarir."""
    bas = ham.find("<ownershipDocument")
    if bas < 0:
        return None
    son = ham.find("</ownershipDocument>", bas)
    return ham[bas:son + len("</ownershipDocument>")] if son > 0 else None


def main() -> int:
    parser = argparse.ArgumentParser(description="Son gunlerin Form 4 dosyalamalari")
    parser.add_argument("--days", type=int, default=7, help="kac gun geriye")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env", override=False)
    ua = os.environ.get("EDGAR_USER_AGENT")
    if not ua:
        log.error(
            "EDGAR_USER_AGENT tanimli degil. SEC kimlik ister ve istek "
            "reddedilir. .env icine ekleyin: EDGAR_USER_AGENT='isim eposta'"
        )
        return 1

    session = _session(ua)
    universe = set(Universe.from_yaml().tickers)
    log.info("evren: %d sembol", len(universe))

    cik_map = cik_ticker_map(session, universe)
    log.info("CIK eslemesi: %d sembol", len(cik_map))
    time.sleep(ISTEK_ARASI)

    bugun = datetime.now().date()
    aday: list[tuple[str, str, date]] = []
    for geri in range(args.days):
        gun = bugun - timedelta(days=geri)
        for cik, yol in gunluk_dosyalamalar(session, gun):
            ticker = cik_map.get(cik)
            if ticker:
                aday.append((ticker, yol, gun))
        time.sleep(ISTEK_ARASI)

    log.info("evrende %d dosyalama bulundu (%d gun)", len(aday), args.days)
    if not aday:
        log.info("yeni dosyalama yok — dosya degistirilmedi")
        return 0

    yeni: list[dict] = []
    for ticker, yol, gun in aday:
        ham = belge_cek(session, yol)
        time.sleep(ISTEK_ARASI)
        if not ham:
            continue
        xml = _xml_govdesi(ham)
        if not xml:
            continue
        try:
            islemler = parse_form4(xml, ticker, gun)
        except Exception as exc:  # noqa: BLE001 — tek bozuk belge tum isi dusurmez
            log.debug("%s ayristirilamadi: %s", yol, exc)
            continue
        for t in islemler:
            # YALNIZCA ACIK PIYASA ALIMI (kod P). Diger kodlar fiyat
            # karari degildir: A odul, M opsiyon kullanimi, F vergi
            # kesintisi. Ayrinti: src/data/insider.py
            if t.transaction_code != "P":
                continue
            yeni.append({
                "ticker": t.ticker,
                "insider": t.insider_name,
                "title": t.officer_title,
                "filed_date": t.filed_date.isoformat(),
                "trade_date": t.transaction_date.isoformat() if t.transaction_date else None,
                "shares": t.shares,
                "price": t.price_per_share,
                "value_usd": t.value_usd,
                "is_senior": bool(t.is_officer or t.is_director),
            })

    log.info("%d alim islemi ayristirildi", len(yeni))

    # ─── BIRLESTIR, UZERINE YAZMA ─────────────────────────────────
    mevcut: list[dict] = []
    if args.output.exists():
        try:
            mevcut = json.loads(args.output.read_text())
        except Exception as exc:  # noqa: BLE001
            log.error("mevcut dosya okunamadi, UZERINE YAZILMIYOR: %s", exc)
            return 1

    def anahtar(r: dict) -> tuple:
        return (r.get("ticker"), r.get("insider"), r.get("filed_date"),
                r.get("trade_date"), r.get("shares"))

    gorulen = {anahtar(r) for r in mevcut}
    eklenen = [r for r in yeni if anahtar(r) not in gorulen]
    birlesik = mevcut + eklenen

    args.output.write_text(json.dumps(birlesik))
    tarihler = sorted(r["filed_date"] for r in birlesik if r.get("filed_date"))
    print()
    print("=" * 64)
    print(f"  onceki kayit  : {len(mevcut):>9,}")
    print(f"  YENI eklenen  : {len(eklenen):>9,}")
    print(f"  toplam        : {len(birlesik):>9,}")
    if tarihler:
        yas = (bugun - date.fromisoformat(tarihler[-1])).days
        bayrak = "  <- BAYAT" if yas > 7 else ""
        print(f"  en yeni kayit : {tarihler[-1]} ({yas} gun){bayrak}")
    print("=" * 64)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
