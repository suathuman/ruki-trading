"""Risk durumunun (ozkaynak, tepe, gunluk/haftalik sayaclar) kaliciligi.

NEDEN: ozkaynak, tepe ve zarar sayaclari her yeniden baslatmada
`initial_equity_usd`'den taze baslardi. launchd KeepAlive sureci surekli
yeniden baslatir; drawdown tam durusu ve gunluk/haftalik zarar limitleri
yeniden baslatmalar arasindaki zarari HIC GORMEZDI.

Bozuk dosya icin sayi UYDURULMAZ: `RiskStateError` firlatilir, cagiran
config'ten baslar ve kritik alarm verir.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

_NUMERIC = ("equity", "peak_equity", "realized_pnl_today", "realized_pnl_week")


class RiskStateError(Exception):
    """Dosya var ama okunamiyor / gecersiz."""


def default_path() -> Path:
    """`RUKI_RISK_STATE` ile degistirilebilir (testler icin conftest fixture'i)."""
    override = os.environ.get("RUKI_RISK_STATE")
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[2] / "data" / "risk_state.json"


class RiskStateStore:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def save(self, state: Any, last_rebase_at: str | None = None) -> None:  # PaperEngineState (duck-typed: risk/ backtest'e bagimli olmasin)
        payload = {
            "equity": state.equity,
            "peak_equity": state.peak_equity,
            "realized_pnl_today": state.realized_pnl_today,
            "realized_pnl_week": state.realized_pnl_week,
            "trades_this_week": state.trades_this_week,
            "day_key": state._day_key.isoformat() if isinstance(state._day_key, date) else None,
            "last_rebase_at": last_rebase_at,
            "week_key": list(state._week_key) if isinstance(state._week_key, tuple) else None,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    def load(self) -> dict | None:
        """Yok -> None. Bozuk/gecersiz -> RiskStateError.

        Donus: sayisal alanlar + `day_key` (date|None) + `week_key` (tuple|None).
        """
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise RiskStateError(f"okunamadi: {exc}") from exc
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("kok nesne degil")
            out: dict = {}
            for k in _NUMERIC:
                v = data[k]
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                    raise ValueError(f"{k} gecersiz: {v!r}")
                out[k] = float(v)
            if out["equity"] <= 0 or out["peak_equity"] < out["equity"] - 1e-9:
                raise ValueError("ozkaynak/tepe tutarsiz")
            n = data["trades_this_week"]
            if isinstance(n, bool) or not isinstance(n, int) or n < 0:
                raise ValueError(f"trades_this_week gecersiz: {n!r}")
            out["trades_this_week"] = n
            dk, wk = data.get("day_key"), data.get("week_key")
            out["day_key"] = date.fromisoformat(dk) if dk is not None else None
            out["week_key"] = (
                (int(wk[0]), int(wk[1])) if wk is not None and len(wk) == 2 else None
            )
            lr = data.get("last_rebase_at")
            out["last_rebase_at"] = lr if isinstance(lr, str) else None
            return out
        except (ValueError, KeyError, TypeError) as exc:
            raise RiskStateError(f"gecersiz icerik: {exc}") from exc
