#!/usr/bin/env python
"""Gunluk veri bakimi — seans kapanisindan sonra calisir.

NEDEN AYRI SUREC:
  Orkestrator veriyi YENILEMIYOR; DB'den okuyor. Indirme islerini ana
  donguye koymak iki sorun uretirdi:

    1. Watchdog. Ana dongu 60 saniye yanit vermezse kill switch
       tetiklenir; birkac dakikalik bir indirme bunu tetiklerdi.
    2. Indirme hatasi islem dongusunu durdururdu — veri tazeleme
       arizasi, islem sisteminin durmasi icin bir sebep degil.

  Bu yuzden bakim ayri bir surectir ve basarisiz olsa bile islem
  sistemi calismaya devam eder (ama VERI SAGLIGI bunu raporlar).

NE YAPAR (sirayla, biri dusarse digeri devam eder):
  1. Gun ici mumlar       — KAYBI KALICI OLAN adimlar, bu yuzden ILK
  2. Uzatilmis seans mumlari — ayni sebep, ayri seri
  3. Kripto mumlari       — 7/24, ayni sebep (kayan pencere)
  4. Gunluk mumlar        — gostergelerin girdisi
  5. Kazanc surprizleri   — earnings_drift'in TEK girdisi
  6. Opsiyon anlik goruntusu — ileriye donuk birikim (60 gun sonra
     olculebilir hale gelir)

SIRA NEDEN BOYLE:
  Adim 1 en basta, cunku tek GERI ALINAMAZ adim odur. Ucretsiz
  kaynaklarda intraday gecmis KAYAN bir penceredir (yfinance 15dk
  icin ~60 gun): bugun indirilmeyen bir gun YARIN ARTIK ALINAMAZ.
  Gunluk mumlar, kazanc ve opsiyon adimlari gec kalirsa telafi
  edilebilir; gun ici veri edilemez.

  Bu adim ONCEDEN HIC ZAMANLANMAMISTI. `accumulate_intraday.py`
  yazilmis ve dosyanin basina crontab satiri bile konmustu, ama ne
  crontab'a ne launchd'ye girmisti. Olculen sonucu (2026-09-10):
  DB'deki en taze 15dk mumu 2026-09-04'tu — dort islem gunu kalici
  olarak kayiptir.

Kullanim:
    ruki daily_maintenance
    ruki daily_maintenance --skip-options
"""

from __future__ import annotations

import argparse
import logging
import subprocess
import sys
import time
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

log = logging.getLogger("bakim")
ROOT = Path(__file__).resolve().parents[1]
PYTHON = str(ROOT / ".venv" / "bin" / "python")


def run_step(name: str, args: list[str], timeout: int = 3600) -> tuple[bool, str]:
    """Bir bakim adimini calistirir; hata AKISI KESMEZ."""
    started = time.time()
    log.info("-> %s", name)
    try:
        result = subprocess.run(
            [PYTHON, *args], cwd=ROOT, capture_output=True,
            text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return False, f"{name}: zaman asimi ({timeout} sn)"
    except Exception as exc:  # noqa: BLE001
        return False, f"{name}: {exc}"

    elapsed = time.time() - started
    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "").strip().splitlines()
        detail = tail[-1][:160] if tail else "cikis kodu " + str(result.returncode)
        return False, f"{name}: {detail}"
    return True, f"{name}: tamam ({elapsed:.0f} sn)"


def main() -> int:
    parser = argparse.ArgumentParser(description="Gunluk veri bakimi")
    parser.add_argument("--skip-options", action="store_true")
    parser.add_argument("--skip-fundamentals", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    from src.monitoring.alerts import AlertLog

    alerts = AlertLog()
    results: list[tuple[bool, str]] = []

    # 1. GUN ICI MUMLAR — ILK, cunku kaybi KALICIDIR.
    #
    #    yfinance 15dk mumlarinda yalnizca son ~60 gunu verir. Bugun
    #    indirilmeyen bir gun yarin artik alinamaz. Diger adimlar gec
    #    kalirsa telafi edilebilir, bu edilemez — bu yuzden en basta ve
    #    kendi zaman asimiyla.
    results.append(run_step(
        "gun ici mumlar (15m)",
        ["scripts/accumulate_intraday.py", "--timeframe", "15m", "--days", "58"],
        timeout=2400,
    ))

    # 2. UZATILMIS SEANS — 08:00-00:00 UTC, ayri seri (15m_ext).
    #
    #    NEDEN: Capital.com bu hisselerde 08:00-00:00 UTC islem sunuyor
    #    (olculdu 2026-09-11: 8 enstrumanin 7'si), sistem ise NYSE
    #    takvimiyle 13:30-20:00 kullaniyor — mevcut pencerenin %41'i.
    #    ABD uzatilmis seansi TAM OLARAK o boslugu dolduruyor.
    #
    #    Bu adimin kaybi da KALICIDIR (ayni kayan pencere), o yuzden
    #    gunluk mumlardan ONCE gelir.
    #
    #    AYRI ETIKET: `15m_ext`. Ayni seriye karistirmak, normal seans
    #    uzerinde yapilmis TUM olcumleri (edge, stop dagilimi, maliyet)
    #    sessizce karsilastirilamaz hale getirirdi. Uzatilmis seans
    #    "daha fazla mum" degil FARKLI BIR REJIM'dir: hacim dusuk,
    #    spread genistir. Once ayri olculur, birlestirilip
    #    birlestirilmeyecegine sonra OLCUM karar verir.
    results.append(run_step(
        "uzatilmis seans mumlari (15m_ext)",
        ["scripts/accumulate_intraday.py", "--timeframe", "15m",
         "--prepost", "--days", "58"],
        timeout=3000,
    ))

    # 3. KRIPTO — 7/24, hisse evreninden BAGIMSIZ.
    #
    #    NEDEN: Capital.com'da BTCUSD/ETHUSD/SOLUSD islem goruyor ve
    #    takvimleri gercekten kesintisiz (olculdu 2026-09-11:
    #    '00:00 - 21:00' + '21:05 - 00:00', gunde 5 dakika ara).
    #    yfinance de 24/24 saat mum veriyor.
    #
    #    BU HENUZ BIR ISLEM KARARI DEGIL, VERI BIRIKIMIDIR.
    #    Kriptoda calisabilecek bir stratejimiz YOK: acik olan tek
    #    strateji earnings_drift ve kriptonun kazanc aciklamasi yoktur.
    #    Once veri birikir, sonra edge OLCULUR, sonra karar verilir.
    #
    #    Ayri bir kapasite notu: kripto marji %50, yani en fazla 2:1
    #    kaldirac — hisselerdeki 5:1'den DAHA KISITLI.
    results.append(run_step(
        "kripto mumlari (15m, 7/24)",
        ["scripts/accumulate_intraday.py", "--timeframe", "15m", "--days", "58",
         "--tickers", "BTC-USD,ETH-USD,SOL-USD,XRP-USD,DOGE-USD,ADA-USD,AVAX-USD,LINK-USD"],
        timeout=1800,
    ))

    # 4. ICERIDEN ALIM — SON GUNLER (insider_cluster'in girdisi).
    #
    #    NEDEN AYRI BIR ADIM: `download_insider.py` SEC'in CEYREKLIK
    #    toplu setini kullanir ve o set GECIKIR. Olculdu (2026-09-14):
    #    en yeni toplu dosya 2026q1, yani 167 gun geride; 2026q2 ve
    #    2026q3 icin SEC HTTP 404 donuyor.
    #
    #    `insider_cluster` son 5 gunun dosyalamasini ister — toplu
    #    kaynakla o kosul CANLIDA ASLA saglanamaz. Bu adim SEC gunluk
    #    dizininden son dosyalamalari ceker ve mevcut dosyaya EKLER.
    results.append(run_step(
        "iceriden alim (son gunler)",
        ["scripts/download_insider_recent.py", "--days", "10"],
        timeout=1800,
    ))

    # 5. KAZANC TAKVIMI — BOSLUK RISKI KORUMASI.
    #
    #    `BlackoutChecker` aciklamadan 2 gun once pozisyon acmayi
    #    engeller. O kural 2026-09-14'e kadar HIC CALISMADI cunku
    #    takvim bombostu — `add_events` hicbir yerden cagrilmiyordu.
    #
    #    Stop yalnizca piyasa ACIKKEN korur; aciklamalar kapanistan
    #    sonra yapilir ve ertesi gun fiyat bosluklu acilir. Bu adim
    #    o boslugun onune gecer.
    #
    #    GUNLUK tazelenir: sirketler tarihi degistirir.
    results.append(run_step(
        "kazanc takvimi (bosluk korumasi)",
        ["scripts/fetch_earnings_calendar.py"],
        timeout=1800,
    ))

    # 6. Gunluk mumlar — gostergelerin girdisi.
    results.append(run_step(
        "gunluk mumlar",
        ["scripts/download_history.py", "--years", "1", "--timeframe", "1d"],
        timeout=2400,
    ))

    # 7. Kazanc surprizleri — earnings_drift'in TEK girdisi.
    #    Bu dusesse strateji yeni sinyal uretemez; kritik alarm.
    if not args.skip_fundamentals:
        results.append(run_step(
            "kazanc surprizleri", ["scripts/download_fundamentals.py"], timeout=3600,
        ))

    # 8. Opsiyon anlik goruntusu — ileriye donuk birikim.
    if not args.skip_options:
        results.append(run_step(
            "opsiyon anlik goruntusu", ["scripts/accumulate_options.py"], timeout=2400,
        ))

    failures = [message for ok, message in results if not ok]

    print()
    print("=" * 68)
    print(f"GUNLUK BAKIM — {datetime.now():%d.%m.%Y %H:%M}")
    print("=" * 68)
    for ok, message in results:
        print(f"  [{'X' if ok else ' '}] {message}")
    print()

    _report_freshness()

    if failures:
        alerts.warning(
            "Gunluk bakimda " + str(len(failures)) + " adim dustu: "
            + "; ".join(failures)[:300],
            source="bakim",
        )
        print(f"  {len(failures)} adim basarisiz — alarm defterine yazildi.")
    print("=" * 68)
    return 1 if failures else 0


def _report_freshness() -> None:
    """Veri gercekten tazelendi mi? Adimin 'tamam' demesi yetmez."""
    print("  VERI TAZELIGI:")

    try:
        from sqlalchemy import func, select

        from src.db.models import Candle
        from src.db.session import session_scope

        with session_scope() as session:
            latest = session.execute(
                select(func.max(Candle.ts)).where(Candle.timeframe == "1d")
            ).scalar()
        if latest:
            age = (date.today() - latest.date()).days
            flag = "  <- BAYAT" if age > 4 else ""
            print(f"    mumlar     : {latest.date()} ({age} gun){flag}")
    except Exception as exc:  # noqa: BLE001
        print(f"    mumlar     : okunamadi ({exc})")

    # GUN ICI TAZELIK AYRICA RAPORLANIR.
    #
    # Adimin "tamam" demesi yetmez ve burada yetmemesinin ozel bir
    # sebebi var: bu verinin bayatlamasi GERI ALINAMAZ. Gunluk mumlar
    # bir hafta sonra da indirilebilir; 15dk mumlari indirilemez.
    # Bu yuzden esik de daha siki (2 islem gunu).
    try:
        from sqlalchemy import func, select

        from src.db.models import Candle
        from src.db.session import session_scope

        with session_scope() as session:
            latest = session.execute(
                select(func.max(Candle.ts)).where(Candle.timeframe == "15m")
            ).scalar()
        if latest:
            age = (date.today() - latest.date()).days
            flag = "  <- BAYAT, KALICI KAYIP" if age > 2 else ""
            print(f"    gun ici    : {latest.date()} ({age} gun){flag}")
        else:
            print("    gun ici    : HIC KAYIT YOK  <- birikim hic calismamis")
    except Exception as exc:  # noqa: BLE001
        print(f"    gun ici    : okunamadi ({exc})")

    try:
        from sqlalchemy import func, select

        from src.db.models import Candle
        from src.db.session import session_scope

        with session_scope() as session:
            latest = session.execute(
                select(func.max(Candle.ts)).where(Candle.timeframe == "15m_ext")
            ).scalar()
            toplam = session.execute(
                select(func.count()).select_from(Candle).where(Candle.timeframe == "15m_ext")
            ).scalar()
        if latest:
            age = (date.today() - latest.date()).days
            flag = "  <- BAYAT, KALICI KAYIP" if age > 2 else ""
            print(f"    uzatilmis  : {latest.date()} ({age} gun, {toplam:,} mum){flag}")
        else:
            print("    uzatilmis  : HIC KAYIT YOK  <- birikim hic calismamis")
    except Exception as exc:  # noqa: BLE001
        print(f"    uzatilmis  : okunamadi ({exc})")

    try:
        from src.data.fundamentals import load_surprises

        rows = load_surprises()
        newest = max(s.filed for s in rows)
        age = (date.today() - newest).days
        window = sum(1 for s in rows if (date.today() - s.filed).days <= 3)
        flag = "  <- BAYAT" if age > 7 else ""
        print(f"    surprizler : {newest} ({age} gun){flag}")
        print(f"    stratejinin 3 gunluk penceresinde: {window} kayit")
        if window == 0:
            print("      NOT: pencerede kayit yok — bugun sinyal beklenmez.")
    except Exception as exc:  # noqa: BLE001
        print(f"    surprizler : okunamadi ({exc})")


if __name__ == "__main__":
    raise SystemExit(main())
