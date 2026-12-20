#!/usr/bin/env python
"""Backtest kosucusu (Bolum 15).

Kullanim:
    ruki run_backtest --tickers AAPL,MSFT --start 2021-01-01
    ruki run_backtest --walkforward
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.backtest.engine import BacktestConfig, BacktestEngine  # noqa: E402
from src.config.loader import load_config  # noqa: E402
from src.data.calendar import MarketCalendar  # noqa: E402
from src.data.historical import load_candles  # noqa: E402
from src.data.universe import Universe  # noqa: E402
from src.db.session import get_engine, session_scope  # noqa: E402
from src.strategies.base import build_default_registry  # noqa: E402
from src.utils.timeutils import UTC  # noqa: E402

log = logging.getLogger("run_backtest")


def parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=UTC)


def main() -> int:
    parser = argparse.ArgumentParser(description="Ruki backtest")
    parser.add_argument("--tickers", help="virgullu liste; verilmezse DB'deki tum semboller")
    parser.add_argument("--timeframe", default="1d")
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--strategies", help="virgullu; verilmezse config'te acik olanlar")
    parser.add_argument("--equity", type=float)
    parser.add_argument("--benchmark", default="SPY")
    parser.add_argument("--walkforward", action="store_true", help="Bolum 15.4 protokolu")
    parser.add_argument("--solo", action="store_true",
                        help="tek strateji olcumu: konfluens esigi devre disi (Bolum 9.1)")
    parser.add_argument("--env", default="paper")
    parser.add_argument("--profile", help="ek config katmani (or. demo_aggressive)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")

    config = load_config(cli_env=args.env, env={"RUKI_ENV": args.env})
    if args.profile:
        import yaml
        from src.config.loader import CONFIG_DIR, _deep_merge
        from src.config.schema import RukiConfig
        overlay = yaml.safe_load((CONFIG_DIR / f"{args.profile}.yaml").read_text()) or {}
        merged = _deep_merge(config.model_dump(mode="json"), overlay)
        merged["environment"] = config.environment.value  # ortam kapisi korunur
        config = RukiConfig.model_validate(merged)
        log.info("profil: %s (risk %%%.0f/islem, %d eszamanli, kaldirac %.1fx)",
                 args.profile, config.risk.risk_per_trade_pct * 100,
                 config.risk.max_concurrent_positions, config.leverage.max_leverage)
    registry = build_default_registry()
    if args.strategies:
        names = [s.strip() for s in args.strategies.split(",")]
        strategies = [registry.get(n) for n in names]
        if any(s is None for s in strategies):
            log.error("bilinmeyen strateji: %s", names)
            return 1
    else:
        strategies = registry.enabled(config.strategies)
    log.info("stratejiler: %s", ", ".join(s.name for s in strategies))

    universe = Universe.from_yaml()
    sectors = {t: universe.sector_of(t) or "unknown" for t in universe.tickers}

    get_engine()
    with session_scope() as session:
        from sqlalchemy import distinct, select

        from src.db.models import Candle

        if args.tickers:
            tickers = [t.strip().upper() for t in args.tickers.split(",")]
        else:
            tickers = [
                r[0] for r in session.execute(
                    select(distinct(Candle.ticker)).where(Candle.timeframe == args.timeframe)
                )
            ]
        tickers = [t for t in tickers if t != args.benchmark]

        data = {}
        for t in tickers:
            df = load_candles(session, t, args.timeframe, parse_date(args.start), parse_date(args.end))
            if not df.empty:
                data[t] = df
        benchmark = load_candles(session, args.benchmark, args.timeframe,
                                 parse_date(args.start), parse_date(args.end))

    if not data:
        log.error("DB'de veri yok — once scripts/download_history.py calistirin")
        return 1
    log.info("%d sembol, %d mum yuklendi", len(data), sum(len(d) for d in data.values()))

    bt_cfg = BacktestConfig(initial_equity=args.equity or config.capital.initial_equity_usd,
                            timeframe=args.timeframe, solo_mode=args.solo)
    if args.solo:
        log.info("SOLO MOD: konfluens esigi devre disi, stratejinin ham edge'i olculuyor")
    engine = BacktestEngine(config, strategies, MarketCalendar("NYSE"), bt_cfg, sectors)

    if args.walkforward:
        from src.backtest.walkforward import run_walkforward

        report = run_walkforward(engine, data, benchmark if not benchmark.empty else None)
        print(report.render())
        return 0 if report.passed else 2

    result = engine.run(data, benchmark if not benchmark.empty else None,
                        start=parse_date(args.start), end=parse_date(args.end))
    print(result.summary())
    if result.rejection_breakdown:
        print("\n  Risk motoru red dagilimi:")
        for code, count in sorted(result.rejection_breakdown.items(), key=lambda x: -x[1]):
            print(f"    {code:24s} {count}")
    ok, failures = result.metrics.passes_phase1_gate()
    print(f"\n  Faz 1 kapisi (PF > 1.2): {'GECTI' if ok else 'KALDI — ' + '; '.join(failures)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
