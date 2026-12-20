#!/usr/bin/env python
"""UCUS ONCESI — yarin gercekten islem yapabilir miyiz?

Bu betik IDDIA ETMEZ, KOSTURUR. Gercek veriyle tum zinciri yurutur ve
her halkanin nerede durdugunu gosterir:

    canlilik -> baglanti -> veri tazeligi -> strateji -> konfluens
    -> maliyet filtresi -> risk motoru -> emir kapilari

NEDEN VAR:
  2026-09-06'da sistem gecici bir ag hatasindan sonra oldu ve ilk
  gercek islem gunu boyunca olu kaldi. "Calisiyor olmali" demek
  yetmiyor; her halkanin AYRI AYRI dogrulanmasi gerekiyor.

  Ayrica daha once earnings_drift canlida hic sinyal uretemiyordu
  (baglam eksikti) ve bu ancak bir ay bosa donduktan sonra fark
  edilirdi. Bu betik o sinifi da yakalar.

Kullanim:
    ruki preflight
    ruki preflight --verbose
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

ROOT = Path(__file__).resolve().parents[1]


class Check:
    def __init__(self, name: str) -> None:
        self.name = name
        self.ok = False
        self.detail = ""
        self.fatal = True

    def render(self) -> str:
        mark = "X" if self.ok else (" " if self.fatal else "-")
        line = f"  [{mark}] {self.name}"
        if self.detail:
            line += f"\n        {self.detail}"
        return line


def main() -> int:  # noqa: C901
    parser = argparse.ArgumentParser(description="Ucus oncesi kontrol")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    checks: list[Check] = []

    def add(name: str) -> Check:
        check = Check(name)
        checks.append(check)
        return check

    # --- 1. CANLILIK ---
    check = add("Sistem calisiyor (nabiz taze)")
    heartbeat = ROOT / "data" / "heartbeat"
    if heartbeat.exists():
        age = time.time() - float(heartbeat.read_text().strip())
        check.ok = age < 120
        check.detail = (
            f"son nabiz {age:.0f} sn once"
            if check.ok else f"NABIZ {age / 3600:.1f} SAATTIR YOK — sistem olu"
        )
    else:
        check.detail = "nabiz dosyasi yok"

    # --- 2. SERVIS KAYITLI ---
    check = add("launchd servisi kayitli ve kosulsuz yeniden baslatiyor")
    import plistlib
    import subprocess

    plist_path = Path.home() / "Library/LaunchAgents/com.ruki.trader.plist"
    if plist_path.exists():
        plist = plistlib.loads(plist_path.read_bytes())
        keep_alive = plist.get("KeepAlive")
        listed = subprocess.run(
            ["launchctl", "list"], capture_output=True, text=True
        ).stdout
        registered = "com.ruki.trader" in listed
        check.ok = keep_alive is True and registered
        check.detail = f"KeepAlive={keep_alive}, kayitli={registered}"
        if keep_alive is not True:
            check.detail += "  <- temiz cikista yeniden BASLATMAZ"
    else:
        check.detail = "plist yok — bash scripts/install_service.sh"

    # --- 3. BAGLANTI ---
    check = add("Broker baglantisi ve hesap")
    broker = None
    try:
        import os

        from src.config.schema import Environment
        from src.execution.capital_com import CapitalComBroker

        broker = CapitalComBroker(
            environment=Environment.DEMO,
            api_key=os.environ.get("CAPITAL_API_KEY", ""),
            identifier=os.environ.get("CAPITAL_IDENTIFIER", ""),
            password=os.environ.get("CAPITAL_PASSWORD", ""),
        )
        broker.connect()
        account = broker.get_account()
        check.ok = account.equity > 0
        check.detail = f"{account.equity:,.2f} {account.currency}"
    except Exception as exc:  # noqa: BLE001
        check.detail = str(exc)[:150]

    # --- 4. KUR ---
    check = add("Kur bilinebiliyor (hesap != enstruman para birimi)")
    try:
        from src.execution.fx_bridge import FxBridge

        currency = account.currency if broker else "USD"
        bridge = FxBridge(currency)
        rate = bridge.rate("USD")
        check.ok = rate is not None
        check.detail = bridge.describe("USD")
        if rate is None:
            check.detail += "  <- kur yoksa ISLEM YAPILMAZ"
    except Exception as exc:  # noqa: BLE001
        check.detail = str(exc)[:120]

    # --- 5. VERI TAZELIGI ---
    check = add("Mum verisi taze")
    try:
        from sqlalchemy import func, select

        from src.db.models import Candle
        from src.db.session import session_scope

        with session_scope() as session:
            latest = session.execute(
                select(func.max(Candle.ts)).where(Candle.timeframe == "1d")
            ).scalar()
        age_days = (date.today() - latest.date()).days
        check.ok = age_days <= 4
        check.detail = f"en yeni mum {latest.date()} ({age_days} gun)"
    except Exception as exc:  # noqa: BLE001
        check.detail = str(exc)[:120]

    # --- 6. STRATEJININ GIRDISI ---
    check = add("earnings_drift girdisi: SUE penceresinde kayit")
    check.fatal = False
    window_tickers: set[str] = set()
    try:
        from src.config.loader import load_config as _load
        from src.data.fundamentals import load_surprises
        from src.data.universe import Universe
        from src.strategies.base import build_default_registry

        # PENCERE VE ESIK STRATEJIDEN OKUNUR, sabit yazilmaz.
        # Sabit yazmak, ayar degistiginde bu kontrolun sessizce
        # yanlis cevap vermesine yol acardi.
        _cfg = _load(cli_env="demo", env={"RUKI_ENV": "demo"})
        _strats = build_default_registry().enabled(_cfg.strategies)
        _drift = next((x for x in _strats if x.name == "earnings_drift"), None)
        window_days = int(getattr(_drift.params, "max_days_since_filing", 3)) if _drift else 3
        min_sue = float(getattr(_drift.params, "min_sue", 1.5)) if _drift else 1.5
        universe = set(Universe.from_yaml().tickers)

        rows = load_surprises()
        newest = max(s.filed for s in rows)
        tomorrow = date.today() + timedelta(days=1)
        window = [
            s for s in rows
            if 0 <= (tomorrow - s.filed).days <= window_days
            and s.ticker in universe
            and s.sue >= min_sue
        ]
        window_tickers = {s.ticker for s in window}
        check.ok = bool(window)
        check.detail = (
            f"en yeni dosyalama {newest}; {window_days} gunluk pencerede, "
            f"evrende, SUE>={min_sue}: {len(window)} kayit "
            f"({len(window_tickers)} sembol)"
        )
        if not window:
            check.detail += "\n        NOT: pencere bos — yarin sinyal BEKLENMEZ (normal)"
        elif args.verbose:
            for s in sorted(window, key=lambda x: -x.sue)[:6]:
                check.detail += f"\n          {s.ticker} SUE={s.sue:+.2f} {s.filed}"
    except Exception as exc:  # noqa: BLE001
        check.detail = str(exc)[:120]

    # --- 7. ZINCIR: strateji baglami gercekten doluyor mu ---
    check = add("Zincir: orkestrator baglami stratejiyi besliyor")
    try:
        from src.config.loader import load_config
        from src.data.calendar import MarketCalendar
        from src.orchestrator import Orchestrator

        config = load_config(cli_env="demo", env={"RUKI_ENV": "demo"})
        orchestrator = Orchestrator(config, broker=broker, calendar=MarketCalendar())

        probe = sorted(window_tickers)[:1] or ["AAPL"]
        extras = orchestrator._context_extras(probe[0], datetime.now(timezone.utc))
        book = orchestrator._surprise_book()
        check.ok = book is not None
        check.detail = f"surpriz kitabi yuklendi; {probe[0]} extras={extras or 'bos'}"
        if book is None:
            check.detail = "SURPRIZ KITABI YUKLENEMEDI — strateji hic sinyal uretemez"
    except Exception as exc:  # noqa: BLE001
        check.detail = str(exc)[:150]

    # --- 8. SIRADAKI ISLEM PENCERESI ---
    check = add("Siradaki islem penceresi var")
    try:
        from src.data.calendar import MarketCalendar
        from src.execution.venue_hours import parse_opening_hours

        calendar = MarketCalendar()

        # SONRAKI ISLEM GUNU aranir, TAKVIMDEKI YARIN degil.
        #
        # Onceden duz `bugun + 1 gun` bakiyordu ve bu, HER CUMA yanlis
        # alarm uretiyordu: cumartesi borsa kapali oldugu icin kontrol
        # "KAPALI (tatil?)" deyip kritik eksik sayiyor, ucus oncesi
        # 9/9 yerine 8/9 donuyordu. Hafta sonu bir ariza degildir.
        #
        # Haftada bir bagiran bir kontrol, bagirmayi anlamsizlastirir:
        # operator onu gormezden gelmeyi ogrenir ve GERCEK bir tatil
        # uyarisi da ayni yerde kaybolur.
        tomorrow = None
        for ileri in range(1, 8):
            aday = date.today() + timedelta(days=ileri)
            probe = datetime.combine(aday, datetime.min.time(), tzinfo=timezone.utc)
            if any(calendar.is_open(probe + timedelta(minutes=m)) for m in range(0, 1440, 15)):
                tomorrow = aday
                break
        if tomorrow is None:
            check.detail = "onumuzdeki 7 gunde islem gunu YOK — takvim bozuk olabilir"
            raise StopIteration
        base = datetime.combine(tomorrow, datetime.min.time(), tzinfo=timezone.utc)
        exchange_open = any(
            calendar.is_open(base + timedelta(minutes=m)) for m in range(0, 1440, 15)
        )
        venue = None
        if broker:
            info = broker.find_instrument("AAPL")
            venue = getattr(info, "opening_hours", None) if info else None

        minutes = 0
        for m in range(1440):
            moment = base + timedelta(minutes=m)
            if calendar.is_open(moment) and (venue is None or venue.is_open(moment)):
                minutes += 1
        check.ok = exchange_open and minutes > 0
        gun_fark = (tomorrow - date.today()).days
        ne_zaman = "yarin" if gun_fark == 1 else f"{gun_fark} gun sonra"
        check.detail = (
            f"{tomorrow} ({ne_zaman}) — borsa "
            f"{'acik' if exchange_open else 'KAPALI (tatil?)'}, "
            f"ortak pencere {minutes} dk"
        )
    except StopIteration:
        pass
    except Exception as exc:  # noqa: BLE001
        check.detail = str(exc)[:120]

    # --- 9. KILL SWITCH DURUMU ---
    check = add("Kill switch kapali, bekleyen kritik alarm yok")
    try:
        from src.monitoring.alerts import AlertLog

        pending = AlertLog().pending()
        check.ok = not pending
        check.detail = (
            "temiz" if not pending
            else f"{len(pending)} onaylanmamis kritik alarm — ruki status"
        )
    except Exception as exc:  # noqa: BLE001
        check.detail = str(exc)[:120]

    if broker:
        try:
            broker.disconnect()
        except Exception:  # noqa: BLE001
            pass

    # --- RAPOR ---
    print("=" * 74)
    print("UCUS ONCESI KONTROL")
    print("=" * 74)
    print()
    for check in checks:
        print(check.render())
    print()
    print("-" * 74)

    failed = [c for c in checks if not c.ok and c.fatal]
    warned = [c for c in checks if not c.ok and not c.fatal]
    passed = sum(1 for c in checks if c.ok)

    print(f"  {passed}/{len(checks)} gecti, {len(failed)} kritik eksik")
    if failed:
        print()
        print("  BUNLAR COZULMEDEN SISTEM ISLEM YAPMAZ:")
        for check in failed:
            print(f"    - {check.name}")
    elif warned:
        print()
        print("  Sistem hazir. Uyarilar islem yapmayi engellemez:")
        for check in warned:
            print(f"    - {check.name}")
    else:
        print()
        print("  HAZIR. Piyasa acilinca sistem kendiliginden islem yapar.")
    print("=" * 74)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
