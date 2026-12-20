"""Gunluk sinyal kapisi ET islem gunune baglidir (UTC gece yarisina degil)."""

from __future__ import annotations

from datetime import UTC, datetime

from src.orchestrator import Orchestrator


def test_sinyal_gunu_ET_dir():
    aksam = datetime(2026, 12, 15, 1, 30, tzinfo=UTC)  # 14 Ara 20:30 ET
    # eski ifade (now.date()) burada ertesi gunu veriyordu:
    assert aksam.date() != Orchestrator._signal_day(aksam)
    assert Orchestrator._signal_day(aksam).isoformat() == "2026-12-14"
    ogle = datetime(2026, 12, 14, 18, 0, tzinfo=UTC)
    assert Orchestrator._signal_day(ogle) == Orchestrator._signal_day(aksam)
