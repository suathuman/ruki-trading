"""Docker healthcheck (docker-compose.yml app servisi).

Ana dongu bir kalp atisi dosyasi yazar; bu betik dosyanin yasini
kontrol eder. Eski ise cikis kodu 1 -> Docker konteyneri saglıksiz
sayar -> 3 ardisik fail sonrasi yeniden baslatir (Bolum 20.1).
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

HEARTBEAT_FILE = Path("/app/data/heartbeat")
MAX_AGE_SECONDS = 120.0


def main(path: Path | None = None, max_age: float = MAX_AGE_SECONDS) -> int:
    target = path or HEARTBEAT_FILE
    if not target.exists():
        print(f"kalp atisi dosyasi yok: {target}", file=sys.stderr)
        return 1
    age = time.time() - target.stat().st_mtime
    if age > max_age:
        print(f"kalp atisi {age:.0f} sn eski (limit {max_age:.0f})", file=sys.stderr)
        return 1
    print(f"saglikli (kalp atisi {age:.0f} sn once)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
