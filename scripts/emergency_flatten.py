#!/usr/bin/env python
"""ACIL DUZLESTIRME (Bolum 20.5 felaket playbook'u).

VPS cokmesi veya sistemin yanit vermemesi durumunda ELLE calistirilir:
tum acik pozisyonlari piyasa emriyle kapatir.

Bu betik orkestratörden BAGIMSIZ calisir — sistemin bozuk olmasi bu
betigin calismasini engellememelidir. Bu yuzden minimum bagimlilik
kullanir ve hicbir yerel duruma guvenmez; brokerin bildirdigi
pozisyonlari kapatir.

Kullanim:
    ruki emergency_flatten --env demo --confirm
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.config.schema import Environment  # noqa: E402

log = logging.getLogger("emergency_flatten")

# Broker HIC acik pozisyon gostermedi (iki okumada da bos liste); hicbir
# sey kapatilmadi. Basari (0) DEGIL: bos liste bir API kesintisi de
# olabilir (bkz. docs/TASARIM_EKSIK_POZISYON.md). control.py bu kodu
# "FLATTEN calistirildi" yerine "pozisyon gorunmedi" diye kaydeder.
EXIT_NOTHING_SEEN = 3
EMPTY_RECHECK_SECONDS = 3.0


def main() -> int:
    # .env YUKLENIR — betik bunu YAPMIYORDU ve sonucu sessiz bir
    # felaketti: acil kapatma calistirildiginda kimlik bilgileri
    # bulunamiyor ve betik
    #     "Capital.com kimlik bilgileri eksik"
    # diyerek CIKIYORDU. Yani operatorun elindeki tek manuel durdurma
    # yolu, tam ihtiyac duyuldugu anda calismiyordu.
    #
    # Orkestrator bunu zaten yapiyor (orchestrator.main); bu betik ise
    # ondan BAGIMSIZ calismak uzere tasarlandigi icin ayni isi kendisi
    # yapmali. "Bagimsiz calisir" iddiasi, bagimsiz calisamamasiyla
    # sonuclanmisti.
    #
    # override=False: kabuktan verilen deger dosyadakinden onceliklidir.
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)

    parser = argparse.ArgumentParser(description="Ruki acil duzlestirme")
    parser.add_argument("--env", required=True, choices=["demo", "live"])
    parser.add_argument("--confirm", action="store_true", help="onaysiz calismaz")
    parser.add_argument("--dry-run", action="store_true", help="yalnizca listele")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    if not args.confirm and not args.dry_run:
        print("--confirm veya --dry-run gerekli. Bu betik GERCEK pozisyonlari kapatir.")
        return 1

    environment = Environment(args.env)
    if environment is Environment.LIVE and os.environ.get("RUKI_CONFIRM_LIVE") != "yes-i-understand":
        print("CANLI hesapta calismak icin RUKI_CONFIRM_LIVE='yes-i-understand' gerekli.")
        return 1

    from src.execution.capital_com import CapitalComBroker

    broker = CapitalComBroker(
        environment=environment,
        api_key=os.environ.get("CAPITAL_API_KEY", ""),
        identifier=os.environ.get("CAPITAL_IDENTIFIER", ""),
        password=os.environ.get("CAPITAL_PASSWORD", ""),
    )
    broker.connect()
    log.info("baglandi: %s", broker.base_url)

    positions = broker.get_positions()
    if not positions:
        # Tek bir bos okuma "pozisyon yok" demek icin yetmez: kisa bir
        # aradan sonra yeniden sorulur.
        time.sleep(EMPTY_RECHECK_SECONDS)
        positions = broker.get_positions()
    if not positions:
        print("Brokerde acik pozisyon GORUNMEDI (iki okumada da bos liste).")
        print("Hicbir sey kapatilmadi. Bos liste API kesintisi de olabilir:")
        print("brokeri (web/uygulama) ELLE kontrol et.")
        return EXIT_NOTHING_SEEN

    print(f"{len(positions)} acik pozisyon:")
    for p in positions:
        stop = f"stop {p.stop_price}" if p.has_stop else "STOP YOK"
        print(f"  {p.ticker} {p.direction.value} {p.size} @ {p.entry_price} ({stop})")

    if args.dry_run:
        print("\n--dry-run: hicbir sey kapatilmadi.")
        return 0

    failures = 0
    for p in positions:
        result = broker.close_position(p.broker_deal_id)
        if result.status.value == "filled":
            print(f"  KAPATILDI {p.ticker} @ {result.filled_price}")
        else:
            failures += 1
            print(f"  BASARISIZ {p.ticker}: {result.reject_reason}")

    remaining = broker.get_positions()
    if remaining:
        print(f"\nUYARI: {len(remaining)} pozisyon HALA ACIK — brokeri MANUEL kontrol et.")
        return 2
    # Bos liste burada da kesinti olabilir: "kapandi" degil "gorunmuyor" denir.
    print("\nKapatma emirleri tamamlandi; broker artik acik pozisyon GOSTERMIYOR.")
    print("Brokerde (web/uygulama) ELLE dogrula.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
