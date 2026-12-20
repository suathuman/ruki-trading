#!/usr/bin/env python
"""Capital.com DEMO baglanti dogrulamasi — Faz 0 + Faz 3b kabul listesi.

Anahtarlar .env'e konduktan SONRA calistirilir. Bolum 25'in kabul
kriterlerini ve Bolum 22'nin Faz 3b hedeflerini gercek demo hesabina
karsi tek tek sinar.

BOLUM 22 — FAZ 3b'NIN AMACI:
    "Sadece API entegrasyonu, baglanti kopma, token yenileme, mutabakat
     testleri. PnL'ine BAKILMAZ."

  Yani bu betik "sistem para kazaniyor mu" diye SORMAZ. Sordugu tek sey:
  "emir gonderebiliyor muyuz, oturum ayakta kaliyor mu, mutabakat
  tutuyor mu?"

Kullanim:
    ruki verify_demo                # okuma-yazma testleri
    ruki verify_demo --with-order   # GERCEK test emri gonderir (demo)
    ruki verify_demo --soak 30      # 30 dk oturum dayanikliligi
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from src.config.schema import Environment  # noqa: E402
from src.core.types import Direction  # noqa: E402
from src.execution.broker_base import BrokerError, OrderRequest, OrderType  # noqa: E402
from src.utils.timeutils import DISPLAY_TZ, now_utc  # noqa: E402

log = logging.getLogger("verify")


@dataclass
class Check:
    name: str
    spec_ref: str
    passed: bool = False
    detail: str = ""
    skipped: bool = False

    def render(self) -> str:
        mark = "-" if self.skipped else ("X" if self.passed else " ")
        line = f"  [{mark}] {self.name}"
        if self.spec_ref:
            line += f"  ({self.spec_ref})"
        if self.detail:
            line += f"\n        {self.detail}"
        return line


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)

    def add(self, name: str, spec_ref: str = "") -> Check:
        check = Check(name, spec_ref)
        self.checks.append(check)
        return check

    @property
    def passed(self) -> int:
        return sum(1 for c in self.checks if c.passed)

    @property
    def failed(self) -> list[Check]:
        return [c for c in self.checks if not c.passed and not c.skipped]

    def render(self) -> str:
        lines = ["═" * 72, "CAPITAL.COM DEMO DOGRULAMASI (Faz 0 + Faz 3b)", "═" * 72, ""]
        lines += [c.render() for c in self.checks]
        lines += ["", "─" * 72,
                  f"  {self.passed}/{len(self.checks)} gecti, {len(self.failed)} basarisiz"]
        if self.failed:
            lines.append("")
            lines.append("  BASARISIZ OLANLAR canliya cikmadan ONCE cozulmeli (Bolum 24).")
        return "\n".join(lines)


def main() -> int:  # noqa: C901
    parser = argparse.ArgumentParser(description="Capital.com demo dogrulamasi")
    parser.add_argument("--with-order", action="store_true",
                        help="GERCEK test emri gonderir ve hemen iptal eder (demo hesap)")
    parser.add_argument("--soak", type=int, metavar="DK",
                        help="oturum dayanikliligi testi (dakika)")
    parser.add_argument("--symbol", default="AAPL")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
    report = Report()

    # --- 1. ORTAM KAPISI (Bolum 20.2) ---
    check = report.add("ENVIRONMENT kapisi: demo config demo hosta gidiyor", "20.2")
    try:
        from src.config.loader import CAPITAL_HOSTS, load_config

        config = load_config(cli_env="demo", env={"RUKI_ENV": "demo"})
        host = CAPITAL_HOSTS[config.environment]
        check.passed = "demo" in host
        check.detail = f"host: {host}"
    except SystemExit as exc:
        check.detail = f"RUKI_ENV=demo olmali. {exc}"
        print(report.render())
        return 1
    except Exception as exc:  # noqa: BLE001
        check.detail = str(exc)
        print(report.render())
        return 1

    # --- 2. KIMLIK VE OTURUM (Bolum 14.1, 25/7) ---
    check = report.add("POST /session: CST + X-SECURITY-TOKEN alindi", "14.1")
    try:
        import os

        from src.execution.capital_com import CapitalComBroker

        broker = CapitalComBroker(
            environment=Environment.DEMO,
            api_key=os.environ.get("CAPITAL_API_KEY", ""),
            identifier=os.environ.get("CAPITAL_IDENTIFIER", ""),
            password=os.environ.get("CAPITAL_PASSWORD", ""),
        )
        broker.connect()
        session = broker.session
        check.passed = session is not None and bool(session.cst)
        check.detail = f"hesap {session.account_id}, para birimi {session.currency}"
    except BrokerError as exc:
        check.detail = f"{exc}\n        API anahtari icin once hesapta 2FA acilmali."
        print(report.render())
        return 1

    # --- 3. HESAP OKUMA ---
    check = report.add("Hesap durumu okunabiliyor", "14.1")
    try:
        account = broker.get_account()
        check.passed = account.equity > 0
        check.detail = (
            f"ozkaynak {account.equity:,.2f} {account.currency}, "
            f"kullanilabilir marj {account.available_margin:,.2f}"
        )
        if account.equity < 1000:
            check.detail += "\n        UYARI: demo bakiyesi dusuk, 2.000 $ senaryosunu yansitmaz"
    except BrokerError as exc:
        check.detail = str(exc)

    # --- 4. EPIC ESLEMESI (spesifikasyona eklenen modul) ---
    check = report.add(f"Epic eslemesi: {args.symbol} bulunabiliyor", "eklenen modul")
    instrument = None
    try:
        instrument = broker.find_instrument(args.symbol)
        check.passed = instrument is not None
        if instrument:
            check.detail = (
                f"epic {instrument.epic}, marj {instrument.margin_rate:.0%}, "
                f"min lot {instrument.min_deal_size}, adim {instrument.deal_size_step}"
            )
            if not instrument.details_loaded:
                check.detail += (
                    "\n        UYARI: marj/lot degerleri VARSAYILAN "
                    "(detay uc noktasi okunamadi)"
                )
            hours = instrument.opening_hours
            if hours is not None:
                check.detail += f"\n        mekan saatleri: {hours.describe()}"
                if not hours.is_open(now_utc()):
                    following = hours.next_open(now_utc())
                    when = (
                        following.astimezone(DISPLAY_TZ).strftime("%d.%m %H:%M")
                        if following else "bilinmiyor"
                    )
                    check.detail += (
                        f"\n        MEKAN SU AN KAPALI — sonraki acilis: {when}"
                    )
        else:
            check.detail = (
                f"{args.symbol} icin CFD bulunamadi — bu sembol EVRENE GIREMEZ. "
                "Bu bir hata degil, evren filtresidir."
            )
    except BrokerError as exc:
        check.detail = str(exc)

    # --- 5. ANLIK KOTASYON (Bolum 7.3 kural 3) ---
    check = report.add("Anlik kotasyon alinabiliyor (emir oncesi fiyat)", "7.3")
    if instrument:
        try:
            quote = broker.get_quote(instrument.epic)
            check.passed = quote.bid > 0 and quote.ask > quote.bid
            check.detail = (
                f"bid {quote.bid} / ask {quote.ask}, spread %{quote.spread_pct * 100:.3f}"
            )
            if quote.spread_pct > 0.002:
                check.detail += "\n        NOT: spread maliyet modelindeki %0.1'den GENIS"
        except BrokerError as exc:
            check.detail = str(exc)
    else:
        check.skipped = True
        check.detail = "epic bulunamadigi icin atlandi"

    # --- 6. POZISYON VE EMIR OKUMA (mutabakat temeli) ---
    check = report.add("Pozisyon ve acik emir listesi okunabiliyor", "14.3")
    try:
        positions = broker.get_positions()
        orders = broker.get_working_orders()
        check.passed = True
        check.detail = f"{len(positions)} pozisyon, {len(orders)} acik emir"
        unprotected = [p for p in positions if not p.has_stop]
        if unprotected:
            check.detail += (
                f"\n        UYARI: {len(unprotected)} pozisyon STOP'SUZ "
                "(Bolum 24 ihlali) — elle stop konmali"
            )
    except BrokerError as exc:
        check.detail = str(exc)

    # --- 7. MUTABAKAT (Bolum 14.3) ---
    check = report.add("Mutabakat calisiyor", "14.3")
    try:
        from src.execution.reconciler import Reconciler
        from src.risk.killswitch import KillSwitch

        kill = KillSwitch()
        reconciler = Reconciler(broker, kill)
        result = reconciler.reconcile([])  # yerel durum bos
        broker_positions = len(broker.get_positions())
        # Brokerda pozisyon varsa uyusmazlik BEKLENIR ve dogru davranistir.
        check.passed = (result.is_clean and broker_positions == 0) or (
            not result.is_clean and broker_positions > 0
        )
        check.detail = result.summary().split("\n")[0]
    except Exception as exc:  # noqa: BLE001
        check.detail = str(exc)

    # --- 8. TEST EMRI (Bolum 25 kabul: emir gonderilip iptal edilebiliyor) ---
    check = report.add("Test emri gonderilip iptal edilebiliyor", "25 kabul")
    if not args.with_order:
        check.skipped = True
        check.detail = "--with-order ile calistirilir (DEMO hesaba gercek emir gonderir)"
    elif not instrument:
        check.skipped = True
        check.detail = "epic bulunamadigi icin atlandi"
    else:
        try:
            quote = broker.get_quote(instrument.epic)
            # Piyasadan UZAK bir limit: dolmasin, yalnizca kabul edilsin.
            far_limit = round(quote.bid * 0.80, 2)
            request = OrderRequest(
                deal_reference=f"VERIFY{int(time.time())}",
                epic=instrument.epic, ticker=args.symbol,
                direction=Direction.LONG,
                size=max(instrument.min_deal_size, instrument.deal_size_step),
                order_type=OrderType.LIMIT,
                stop_price=round(far_limit * 0.90, 2),
                take_profit=round(far_limit * 1.20, 2),
                limit_price=far_limit,
            )
            result = broker.place_order(request)
            check.detail = f"emir sonucu: {result.status.value}"

            if result.broker_deal_id:
                cancelled = broker.cancel_order(result.broker_deal_id)
                check.detail += f", iptal: {'basarili' if cancelled else 'BASARISIZ'}"
                check.passed = cancelled
            elif result.reject_reason:
                check.detail += f" — {result.reject_reason}"
        except Exception as exc:  # noqa: BLE001
            check.detail = str(exc)

    # --- 9. OTURUM DAYANIKLILIGI (Bolum 24: 24 saat kesintisiz) ---
    check = report.add(
        f"Oturum dayanikliligi ({args.soak or 0} dk)"
        if args.soak else "Oturum dayanikliligi (24 saat)",
        "24",
    )
    if not args.soak:
        check.skipped = True
        check.detail = (
            "--soak 30 ile kisa test. Bolum 24'un 24 saatlik sarti icin "
            "sistemi demo modda bir gun calistirin."
        )
    else:
        deadline = now_utc() + timedelta(minutes=args.soak)
        pings = failures = 0
        log.info("oturum testi basladi (%d dk)...", args.soak)
        while now_utc() < deadline:
            time.sleep(60)
            if broker.keepalive():
                pings += 1
            else:
                failures += 1
                log.warning("keepalive basarisiz (#%d)", failures)
        check.passed = failures == 0 and pings > 0
        check.detail = f"{pings} basarili keepalive, {failures} basarisiz"

    broker.disconnect()

    print()
    print(report.render())
    print()
    if not report.failed:
        print("  Faz 3b'ye hazir. Sistemi demo modda calistirmak icin:")
        print("      ruki start")
        print()
        print("  HATIRLATMA (Bolum 15.3): demo PnL'ine BAKILMAZ. Faz 3b'nin")
        print("  amaci API entegrasyonu ve baglanti dayanikliligini dogrulamak;")
        print("  kar/zarar karari KENDI paper motorumuzda verilir.")
    return 0 if not report.failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
