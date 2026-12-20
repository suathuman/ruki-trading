#!/usr/bin/env python
"""Veri tazeligi kontrolu — 8 aylik birikimi koruyan katman.

KORUNAN SENARYO: cron sessizce basarisiz olur, uc ay sonra fark edilir.
Gunluk mumda telafi edilebilir; INTRADAY'DE KALICI KAYIP (kayan pencere).

crontab (birikim islerinden SONRA):
    0 0 * * 1-5 cd /opt/ruki && .venv/bin/ruki check_health --alert

Cikis kodu:
    0 = saglikli
    1 = uyari
    2 = kritik
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from src.monitoring.data_health import HealthLevel, check_health  # noqa: E402

log = logging.getLogger("health")


def main() -> int:
    parser = argparse.ArgumentParser(description="Ruki veri tazeligi kontrolu")
    parser.add_argument("--alert", action="store_true", help="sorun varsa Telegram'a bildir")
    parser.add_argument("--quiet", action="store_true", help="saglikliysa cikti verme")
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING, format="%(levelname)-7s %(message)s")

    report = check_health()

    if not (args.quiet and report.is_healthy):
        print(report.render())

    if args.alert:
        text = report.alert_text()
        if text:
            from src.monitoring.alerts import AlertLog, Severity

            notifier = AlertLog()
            severity = (
                Severity.CRITICAL if report.level is HealthLevel.CRITICAL else Severity.WARNING
            )
            notifier.send(text, severity)

    return {HealthLevel.OK: 0, HealthLevel.WARNING: 1, HealthLevel.CRITICAL: 2}[report.level]


if __name__ == "__main__":
    raise SystemExit(main())
