"""Kaldirac merdiveninin ulasilamayan basamaklari gorunur olmali.

`risk.max_drawdown_pct` asildiginda kill switch TAM DURUS yapar; o esikten
sonra gelen merdiven basamaklari hic devreye giremez. demo.yaml'da tam
durus %30, basamaklar 0.45 ve 0.60 ise olu kod. Sessizce yok sayilmasin.
"""

from __future__ import annotations

import logging

from src.config.loader import load_config


def _demo():
    return load_config(cli_env="demo", env={"RUKI_ENV": "demo"})


def test_demo_config_reports_rungs_beyond_the_full_stop():
    cfg = _demo()
    dead = cfg.unreachable_drawdown_rungs()
    assert [r.dd for r in dead] == [0.45, 0.60]


def test_rung_straddling_the_full_stop_is_reachable():
    """0.33 basamagi 0.22 < dd <= 0.30 araliginda gecerlidir — olu DEGIL."""
    cfg = _demo()
    assert 0.33 not in [r.dd for r in cfg.unreachable_drawdown_rungs()]


def test_orchestrator_warns_about_dead_rungs_at_startup(calendar, caplog):
    from src.execution.mock_broker import MockBroker
    from src.orchestrator import Orchestrator

    config = _demo()
    caplog.set_level(logging.WARNING, logger="ruki")
    Orchestrator(config, broker=MockBroker(equity=1000.0), calendar=calendar)
    assert any("ulasilamaz" in r.getMessage() for r in caplog.records)
