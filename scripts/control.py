#!/usr/bin/env python
"""RUKI KONTROL — durdur, duraklat, pozisyonlari kapat.

Telegram komutlarinin yerine gecer. Aradaki fark kasitlidir:

  Telegram'da `/killswitch` yazmak bir mesaj gondermekti — yanlislikla,
  yanlis sohbete, ya da telefonun cebinde tetiklenebilirdi.

  Burada her yikici eylem ACIKCA onaylanir. Otonom bir sistemi
  durdurmak nadir ve ciddi bir karardir; bir tusa basmak kadar kolay
  OLMAMALIDIR.

KOMUTLAR:
    --status        durum ozeti (scripts/status.py'nin kisasi)
    --pause         yeni islem alma, aciklari TUT
    --resume        duraklatmayi kaldir
    --killswitch    kill switch: yeni emir yok + acik emirler iptal
    --flatten       TUM POZISYONLARI KAPAT (piyasa emriyle)

PAUSE ile KILLSWITCH farki (Bolum 11.7):
    pause      : yeni islem alinmaz, acik pozisyonlar KENDI stop/hedefine
                 gore yonetilmeye devam eder. Geri alinabilir.
    killswitch : yeni emir yok, bekleyen emirler iptal, kaldiracli
                 pozisyonlar kapatilir. Elle acilmayi gerektirir.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()


def _confirm(action: str, consequence: str) -> bool:
    """Yikici eylem icin acik onay.

    Yazilmasi gereken metin eylemin ADIDIR; "y" degil. Bir harfe
    basmak refleks, kelime yazmak karardir.
    """
    print()
    print("!" * 68)
    print(f"  {action}")
    print(f"  SONUC: {consequence}")
    print("!" * 68)
    print()
    try:
        answer = input(f'  Onaylamak icin "{action}" yazin: ').strip()
    except (EOFError, KeyboardInterrupt):
        print("\n  Iptal edildi.")
        return False
    if answer != action:
        print("  Eslesmedi — hicbir sey yapilmadi.")
        return False
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Ruki kontrol")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--status", action="store_true")
    group.add_argument("--pause", action="store_true",
                       help="yeni islem alma, aciklari tut")
    group.add_argument("--resume", action="store_true")
    group.add_argument("--killswitch", action="store_true",
                       help="kill switch devreye al")
    group.add_argument("--flatten", action="store_true",
                       help="TUM pozisyonlari piyasa emriyle kapat")
    parser.add_argument("--yes", action="store_true",
                        help="onay sorma (otomasyon icin)")
    args = parser.parse_args()

    from src.monitoring.alerts import AlertLog

    alerts = AlertLog()

    if args.status:
        from subprocess import call

        return call([sys.executable, str(Path(__file__).parent / "status.py")])

    if args.pause:
        alerts.warning("DURAKLATILDI (elle) — yeni islem alinmayacak",
                       source="control")
        print("  Duraklatildi. Acik pozisyonlar kendi stop/hedefine gore")
        print("  yonetilmeye devam eder. Kaldirmak icin: --resume")
        return 0

    if args.resume:
        alerts.send("Duraklatma kaldirildi (elle)", source="control")
        print("  Devam ediliyor.")
        return 0

    if args.killswitch:
        if not args.yes and not _confirm(
            "KILLSWITCH",
            "Yeni emir alinmaz, bekleyen emirler iptal edilir, "
            "kaldiracli pozisyonlar kapatilir. Elle acilmasi gerekir.",
        ):
            return 1
        alerts.critical("KILL SWITCH elle devreye alindi", source="control")
        print("  Kill switch devrede.")
        print("  Sistem calisiyorsa bir sonraki dongude uygulanir.")
        return 0

    if args.flatten:
        if not args.yes and not _confirm(
            "FLATTEN",
            "TUM acik pozisyonlar PIYASA EMRIYLE kapatilir. "
            "Bu geri alinamaz ve slipaj maliyeti dogurur.",
        ):
            return 1
        # ARGUMANLAR GECIRILIR.
        #
        # Onceden hicbiri gecirilmiyordu ve `emergency_flatten.py`
        # `--env`i ZORUNLU tutuyor: komut her seferinde argparse
        # hatasiyla oluyordu. Yani "TUM pozisyonlari kapat" dugmesi
        # HIC calismamisti — operatorun elindeki son care, tam
        # ihtiyac duyuldugu anda kirikti.
        #
        # --confirm burada verilir cunku onayi kullanicidan zaten
        # BU betik aldi (yukaridaki _confirm); alt betige tekrar
        # sordurmak, otomasyonda sonsuza kadar bekleyen bir komut olurdu.
        import os
        from subprocess import call

        env = os.environ.get("RUKI_ENV", "demo")
        print(f"  Pozisyon kapatma calistiriliyor ({env})...")
        code = call([
            sys.executable,
            str(Path(__file__).parent / "emergency_flatten.py"),
            "--env", env,
            "--confirm",
        ])

        # ALARM SONUCU BILEREK yazilir.
        #
        # Onceden cagrIdan ONCE yaziliyordu: komut argparse hatasiyla
        # olse bile alarm defterine "FLATTEN elle calistirildi" gecmis
        # oluyordu. Yapilmamis bir mudahaleyi yapilmis gibi kaydetmek,
        # hic kaydetmemekten kotudur — operator pozisyonlarin
        # kapatildigini sanir.
        if code == 0:
            alerts.critical("FLATTEN elle calistirildi", source="control")
        else:
            alerts.critical(
                f"FLATTEN BASARISIZ (cikis {code}) — POZISYONLAR ACIK OLABILIR",
                source="control",
            )
            print("  BASARISIZ. Pozisyonlari brokerde ELLE kontrol et.")
        return code

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
