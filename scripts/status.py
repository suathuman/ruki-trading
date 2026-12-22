#!/usr/bin/env python
"""RUKI DURUM — sisteme girdiginde ilk bakacagin yer.

Telegram kaldirildi; sistem otonom calisir ve sen girip kontrol
edersin. Bu betik "ben yokken ne oldu" sorusunun tek cevabidir.

GOSTERIM SIRASI KASITLI:
  1. Onaylanmamis KRITIK alarmlar    — once bunlar, cunku eylem ister
  2. Sistem durumu                    — calisiyor mu, kill switch acik mi
  3. Acik pozisyonlar                 — para nerede
  4. Son islemler ve PnL
  5. Veri sagligi

Kullanim:
    ruki status           # ozet
    ruki status --full    # her sey
    ruki status --alerts  # yalnizca alarmlar
"""

from __future__ import annotations

import argparse
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402


def _rule(title: str) -> str:
    return f"\n{'─' * 72}\n{title}\n{'─' * 72}"


def show_alerts(full: bool = False) -> int:
    """Onaylanmamis kritik alarmlar. Sayilari doner."""
    from src.monitoring.alerts import AlertLog, Severity

    book = AlertLog()
    pending = book.pending()

    if pending:
        print()
        print("!" * 72)
        print(f"  {len(pending)} ONAYLANMAMIS KRITIK ALARM")
        print("!" * 72)
        for alert in pending:
            print(alert.render())
        print()
        print("  Gordukten sonra: ruki status --ack")
    else:
        print(_rule("ALARMLAR"))
        print("  Onaylanmamis kritik alarm yok.")

    recent = book.recent(20 if full else 8, Severity.WARNING)
    if recent:
        print(f"\n  Son {len(recent)} uyari/kritik:")
        for alert in recent:
            print(alert.render())
    return len(pending)


def show_control_state() -> None:
    """Kontrol dosyasi ve kalici risk durumu (salt okunur).

    Yeniden baslatmadan sonra ilk bakilacak yer: kill switch / duraklatma /
    fail-safe ve botun hangi ozkaynak-tepe degerleriyle calistigi. Dosya
    yoksa bot henuz yeni kodla bir tick calistirmamistir.
    """
    from src.risk.killswitch import ControlStateError, default_state_path, load_state
    from src.risk.state_store import RiskStateError, RiskStateStore
    from src.risk.state_store import default_path as risk_state_path

    print(_rule("KONTROL VE RISK DURUMU"))
    path = default_state_path()
    try:
        data = load_state(path)
    except ControlStateError as exc:
        print(f"  Kontrol dosyasi OKUNAMADI ({exc}) — bot yeni girisleri engeller.")
        data = None
    if data is not None:
        if not data:
            print("  Kontrol dosyasi yok (yeni kod henuz calismadi ya da hic yazilmadi).")
        else:
            engaged = bool(data.get("engaged"))
            paused = bool(data.get("operator_paused"))
            print(f"  Kill switch : {'DEVREDE' if engaged else 'kapali'}")
            if engaged and isinstance(data.get("event"), dict):
                ev = data["event"]
                print(f"    sebep     : {ev.get('reason', '?')} — {ev.get('message', '')} ({ev.get('at', '?')})")
            print(f"  Duraklatma  : {'EVET (operator)' if paused else 'hayir'}")
            req = data.get("rebase_request")
            if isinstance(req, dict):
                print(f"  Tepe sifirlama istegi bekliyor: {req.get('at', '?')} — {req.get('note', '')}")

    try:
        risk = RiskStateStore(risk_state_path()).load()
    except RiskStateError as exc:
        print(f"  Risk durumu OKUNAMADI ({exc}) — bot config degerleriyle baslar.")
        return
    if risk is None:
        print("  Risk durumu dosyasi yok.")
        return
    equity, peak = risk["equity"], risk["peak_equity"]
    dd = (peak - equity) / peak if peak > 0 else 0.0
    print(f"  Ozkaynak    : {equity:,.2f}   tepe {peak:,.2f}   dusus %{dd * 100:.1f}")


def show_liveness() -> bool:
    """Sistem CANLI mi? En ustte ve en gorunur soru.

    NEDEN BURADA VE NEDEN ONCE:
      2026-09-06'da sistem gecici bir ag hatasindan sonra oldu ve
      SALI GUNU BOYUNCA olu kaldi. Kimse fark etmedi; kullanici
      "bugun hic islem yapmamis" diye sordugunda ortaya cikti.

      "Islem yok" iki cok farkli seyin ayni gorunen sonucudur:
        - sinyal cikmadi   (normal, beklenen)
        - sistem olu       (felaket)
      Ikisini ayirt etmek dakikalar degil SANIYELER almali.

    Returns:
        True: canli. False: olu ya da takilmis.
    """
    import time
    from pathlib import Path as _Path

    heartbeat = _Path(__file__).resolve().parents[1] / "data" / "heartbeat"
    print(_rule("CANLILIK"))

    if not heartbeat.exists():
        print("  [ ] Nabiz dosyasi YOK — sistem hic calismamis olabilir")
        print("      Baslatmak icin: bash scripts/install_service.sh")
        return False

    try:
        age = time.time() - float(heartbeat.read_text().strip())
    except (ValueError, OSError) as exc:
        print(f"  [ ] Nabiz okunamadi: {exc}")
        return False

    # Tick 5 saniyede bir; 120 saniye sessizlik takilma demektir.
    if age > 120:
        hours = age / 3600
        print(f"  [ ] SISTEM OLU — {hours:.1f} saattir nabiz yok")
        print()
        print("      Servis durumu:")
        import subprocess

        result = subprocess.run(
            ["launchctl", "list"], capture_output=True, text=True,
        )
        rows = [r for r in result.stdout.splitlines() if "ruki" in r]
        for row in rows or ["      (servis kayitli degil)"]:
            print(f"        {row.strip()}")
        print()
        print("      Baslatmak icin: bash scripts/install_service.sh")
        print("      Son hatalar   : tail -40 logs/ruki.log")
        return False

    print(f"  [X] Canli — son nabiz {age:.0f} saniye once")
    return True


def show_system() -> None:
    from src.db.session import session_scope
    from src.monitoring.metrics import REGISTRY

    print(_rule("SISTEM"))
    try:
        with session_scope() as session:
            from sqlalchemy import func, select

            from src.db.models import Candle, Trade

            candles = session.execute(select(func.count()).select_from(Candle)).scalar()
            trades = session.execute(select(func.count()).select_from(Trade)).scalar()
            open_trades = session.execute(
                select(func.count()).select_from(Trade).where(Trade.timestamp_close.is_(None))
            ).scalar()
        print(f"  Veritabani  : {candles:,} mum, {trades:,} islem "
              f"({open_trades} acik)")
    except Exception as exc:  # noqa: BLE001
        print(f"  Veritabani  : ERISILEMIYOR — {exc}")

    print(f"  Calisma     : {REGISTRY.uptime_seconds / 3600:.1f} saat")


def show_config() -> None:
    import os

    from src.config.loader import load_config

    print(_rule("YURURLUKTEKI AYAR"))
    env = os.environ.get("RUKI_ENV", "paper")
    try:
        config = load_config(cli_env=env, env={"RUKI_ENV": env})
    except SystemExit:
        print(f"  RUKI_ENV={env} ile config yuklenemedi.")
        return

    enabled = [
        name for name, strategy in config.strategies.items()
        if (strategy.get("enabled") if isinstance(strategy, dict)
            else getattr(strategy, "enabled", False))
    ]
    print(f"  Ortam       : {config.environment.value}   "
          f"broker: {config.capital.broker.value}")
    print(f"  Risk/islem  : %{config.risk.risk_per_trade_pct * 100:.0f}   "
          f"eszamanli: {config.risk.max_concurrent_positions}   "
          f"kaldirac: {config.leverage.max_leverage}x")
    print(f"  Stratejiler : {', '.join(sorted(enabled)) or 'HICBIRI ACIK DEGIL'}")

    if config.risk.risk_per_trade_pct >= 0.20:
        print()
        print("  NOT: hedef arayici ayar acik (%30). Olculen sonucu:")
        print("       10x'e ulasma %6.17, 12 ayda iflas %97.9")
        print("       Dusurmek icin: ruki decide")


def show_positions() -> None:
    from sqlalchemy import select

    from src.db.models import Trade
    from src.db.session import session_scope
    from src.monitoring.status import format_positions

    print(_rule("ACIK POZISYONLAR"))
    # KAYNAK `positions` TABLOSUDUR, `trades` DEGIL.
    #
    # YAKALANAN KUSUR (2026-09-10): burasi acik pozisyonlari
    # `Trade.timestamp_close IS NULL` ile ariyordu. Ama `trades`
    # tablosuna kayit yalnizca pozisyon KAPANIRKEN yazilir
    # (`PaperEngine._record`); acik pozisyonlar `positions` tablosunda
    # yasar (`PositionStore`).
    #
    # Sonucu: brokerde 3 acik pozisyon varken `ruki status`
    # "Acik pozisyon yok" diyordu. Bir izleme yuzeyinin sessizce
    # yanlis olmasi, hic olmamasindan kotudur — kullanici sisteme
    # bakip "her sey yolunda" sonucunu cikarir.
    from src.db.models import Position

    try:
        with session_scope() as session:
            rows = session.execute(
                select(Position).where(Position.is_open.is_(True))
            ).scalars().all()
            payload = [
                {
                    "ticker": r.ticker,
                    "direction": getattr(r.direction, "value", str(r.direction)),
                    "entry_price": r.entry_price,
                    "size": r.size,
                    "stop": r.stop,
                    "target": r.target,
                    "opened_at": r.opened_at,
                    "strategy": (r.signal_snapshot or {}).get("strategy", "?"),
                    "max_holding_days": (r.signal_snapshot or {}).get("max_holding_days"),
                    "neden_calismali": (r.signal_snapshot or {}).get("neden_calismali"),
                    "neden_yanilmis_olurum": (r.signal_snapshot or {}).get("neden_yanilmis_olurum"),
                }
                for r in rows
            ]
        if not payload:
            print("  Acik pozisyon yok.")
            return
        print(format_positions(payload))

        # SURE BAZLI CIKIS NE ZAMAN: pozisyonun tezi ne zaman bitiyor.
        # Penceresi olmayan (kurtarilmis) pozisyon ayrica belirtilir —
        # o pozisyon sure ile KAPANMAZ ve bunu bilmek gerekir.
        print()
        print("  TUTMA PENCERESI:")
        for p in payload:
            limit = p.get("max_holding_days")
            opened = p.get("opened_at")
            if limit and opened:
                due = opened + timedelta(days=float(limit))
                print(f"    {p['ticker']:<6} {p['strategy']:<15} "
                      f"sure cikisi {due:%d.%m %H:%M} ({float(limit):.1f} gun)")
            else:
                print(f"    {p['ticker']:<6} {p['strategy']:<15} "
                      f"penceresi YOK — yalnizca stop/hedef ile kapanir")
    except Exception as exc:  # noqa: BLE001
        print(f"  Okunamadi: {exc}")


def show_health() -> None:
    print(_rule("VERI SAGLIGI"))
    try:
        from src.monitoring.data_health import check_health

        report = check_health()
        text = report.alert_text()
        print(f"  {text}" if text else "  Tum kaynaklar taze.")
    except Exception as exc:  # noqa: BLE001
        print(f"  Kontrol edilemedi: {exc}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Ruki durum raporu")
    parser.add_argument("--full", action="store_true", help="tum detaylar")
    parser.add_argument("--alerts", action="store_true", help="yalnizca alarmlar")
    parser.add_argument("--ack", action="store_true",
                        help="kritik alarmlari okundu isaretle")
    args = parser.parse_args()
    load_dotenv()

    if args.ack:
        from src.monitoring.alerts import AlertLog

        count = AlertLog().acknowledge_all()
        print(f"{count} kritik alarm okundu isaretlendi.")
        return 0

    print("=" * 72)
    print("RUKI DURUM")
    print("=" * 72)

    alive = show_liveness()
    pending = show_alerts(args.full)
    show_control_state()
    if args.alerts:
        return 1 if pending else 0

    show_config()
    show_system()
    show_positions()
    show_health()

    print()
    print("=" * 72)
    if not alive:
        print("  SISTEM CALISMIYOR — islem yapilmiyor.")
    if pending:
        print(f"  {pending} kritik alarm ILGI BEKLIYOR.")
    print("  Plan: ruki demo_plan")
    print("  Durdur: ruki control --killswitch")
    print("=" * 72)
    return 0 if (alive and not pending) else 1


if __name__ == "__main__":
    raise SystemExit(main())
