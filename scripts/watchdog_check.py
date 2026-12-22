#!/usr/bin/env python
"""Bagimsiz nabiz ve alarm denetcisi (ders L043 / L062, docs/dersler.yaml).

Izlenen sistemden AYRI calisir (ayri bir launchd job'i, 5 dk'da bir):
  1. Kalp atisi `data/heartbeat` (ana dongu her tick'te yazar) eskiyse
     -> alarm defterine KRITIK "NABIZ YOK" + macOS bildirimi; cikis 1.
  2. 30 dk'dan eski, onaylanmamis KRITIK alarm varsa -> yeniden bildirim;
     cikis 2. (Knight dersi: uyari yazildi ama kimse okumadi.)
  Saglikliysa cikis 0, hicbir sey yazilmaz.

Brokera dokunmaz, botu yeniden baslatmaz, hicbir durumu degistirmez; yalniz
okur, uyarir. Ayni sorun icin bildirim RENOTIFY_SECONDS'ta bir tekrarlanir
(durum: `data/watchdog_state.json`); sorun gecince durum temizlenir.

Kurulum (kullanici karari; otomatik KURULMAZ): docs/YENIDEN_BASLATMA.md.
Ortam degiskenleri (testler icin): RUKI_HEARTBEAT, RUKI_WATCHDOG_STATE,
RUKI_ALERT_LOG.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

MAX_HEARTBEAT_AGE = 300.0  # sn; ana dongu tick'i bunun cok altinda
CRITICAL_UNACKED_AFTER = 30 * 60.0
RENOTIFY_SECONDS = 30 * 60.0
FUTURE_SKEW_TOLERANCE = 120.0  # sn; bundan ileri zaman damgasi saat kaymasi sayilir
JOB_INTERVAL = 300.0  # launchd StartInterval ile ayni
WAKE_GAP = 3 * JOB_INTERVAL  # onceki calismadan bu kadar uzun ara -> Mac uyuyordu
RECHECK_DELAY = 30.0  # eski gorunen kalp atisini alarmdan once bir kez daha bak


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _heartbeat_path() -> Path:
    return Path(os.environ.get("RUKI_HEARTBEAT", ROOT / "data" / "heartbeat"))


def _state_path() -> Path:
    return Path(os.environ.get("RUKI_WATCHDOG_STATE", ROOT / "data" / "watchdog_state.json"))


def notify(title: str, body: str) -> None:
    """macOS bildirimi. Metin argv ile gecer: tirnak/enjeksiyon kacisi gerekmez."""
    import subprocess

    subprocess.run(
        ["osascript", "-e", "on run argv",
         "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
         "-e", "end run", title, body],
        check=False, timeout=10, capture_output=True,
    )


def heartbeat_age(path: Path, now: float) -> float | None:
    """Saniye cinsinden yas; dosya yoksa None.

    Icerik (epoch) tercih edilir. Okunamaz/bozuksa ya da saat kaymasiyla
    gelecekteyse dosyanin degisme zamani kullanilir: gelecekteki bir damga
    asla 'cok taze' sayilmaz.
    """
    try:
        mtime = path.stat().st_mtime
    except FileNotFoundError:
        return None
    try:
        stamp = float(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        stamp = None
    if stamp is None or not math.isfinite(stamp) or stamp > now + FUTURE_SKEW_TOLERANCE:
        stamp = mtime
    return max(0.0, now - stamp)


def _load_state() -> dict[str, float]:
    try:
        data = json.loads(_state_path().read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}
        now = time.time()
        out = {}
        for k, v in data.items():
            value = float(v)
            # Sonsuz/NaN ya da gelecekteki (saat geri alindi) degerler bildirimi
            # susturmasin: yok sayilir.
            if math.isfinite(value) and value <= now + FUTURE_SKEW_TOLERANCE:
                out[k] = value
        return out
    except (OSError, ValueError, TypeError):
        return {}


def _save_state(state: dict[str, float]) -> None:
    path = _state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        print(f"watchdog durumu yazilamadi: {exc}", file=sys.stderr)


def _should_notify(state: dict[str, float], key: str, now: float) -> bool:
    last = state.get(key)
    return last is None or now - last >= RENOTIFY_SECONDS


def _safe_notify(title: str, body: str) -> None:
    try:
        notify(title, body)
    except Exception as exc:  # noqa: BLE001 - bildirim hatasi denetimi dusurmemeli
        print(f"bildirim gonderilemedi: {exc}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ruki bagimsiz nabiz/alarm denetcisi")
    parser.add_argument("--max-age", type=float, default=MAX_HEARTBEAT_AGE)
    args = parser.parse_args(argv)

    now = time.time()
    state = _load_state()
    code = 0
    last_run = state.get("last_run")
    state["last_run"] = now
    woke_up = last_run is not None and now - last_run > WAKE_GAP

    age = heartbeat_age(_heartbeat_path(), now)
    if (age is None or age > args.max_age) and not woke_up:
        # Bir kez daha bak: bot uykudan yeni uyanmis ya da uzun bir tick'te olabilir.
        _sleep(RECHECK_DELAY)
        now = time.time()
        age = heartbeat_age(_heartbeat_path(), now)
    if (age is None or age > args.max_age) and woke_up:
        # Mac uyuyordu: bot henuz tick atmamis olabilir. Bu tur alarm yok;
        # sorun surerse bir sonraki tur (5 dk) yakalar.
        print("uyku sonrasi ilk tur: kalp atisi bir sonraki turda denetlenecek")
    elif age is None or age > args.max_age:
        code = 1
        detail = "kalp atisi dosyasi yok" if age is None else f"son kalp atisi {age / 60:.0f} dk once"
        if _should_notify(state, "heartbeat", now):
            try:
                from src.monitoring.alerts import AlertLog

                AlertLog(echo=False).critical(f"NABIZ YOK: {detail}", source="watchdog")
            except Exception as exc:  # noqa: BLE001
                print(f"alarm defterine yazilamadi: {exc}", file=sys.stderr)
            _safe_notify("Ruki: NABIZ YOK", f"{detail}. Botu kontrol et.")
            state["heartbeat"] = now
        print(f"SAGLIKSIZ: {detail}")
    else:
        state.pop("heartbeat", None)

    try:
        from src.monitoring.alerts import AlertLog

        pending = AlertLog(echo=False).pending()
    except Exception as exc:  # noqa: BLE001
        print(f"alarm defteri okunamadi: {exc}", file=sys.stderr)
        pending = []
    def _age_s(ts: datetime) -> float:
        if ts.tzinfo is None:  # eski/elle yazilmis satir: UTC say
            ts = ts.replace(tzinfo=UTC)
        return (datetime.now(UTC) - ts).total_seconds()

    stale = [a for a in pending
             if a.source != "watchdog" and _age_s(a.ts) >= CRITICAL_UNACKED_AFTER]
    if stale:
        code = code or 2
        if _should_notify(state, "critical", now):
            _safe_notify(f"Ruki: {len(stale)} KRITIK alarm onaysiz",
                         stale[-1].text[:180])
            state["critical"] = now
        print(f"ONAYSIZ KRITIK: {len(stale)}")
    else:
        state.pop("critical", None)

    _save_state(state)
    if code == 0 and age is not None and age <= args.max_age:
        print(f"saglikli (kalp atisi {age:.0f} sn once)")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
