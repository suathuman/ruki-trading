#!/usr/bin/env python
"""Reflect raporu uretici (Bolum 17.9).

Kullanim:
    ruki run_reflect --weekly
    ruki run_reflect --from-backtest --days 90
"""

from __future__ import annotations

import argparse
import json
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
from src.reflect.analyzer import ReflectAnalyzer  # noqa: E402
from src.strategies.base import build_default_registry  # noqa: E402
from src.utils.timeutils import UTC  # noqa: E402

log = logging.getLogger("run_reflect")


def main() -> int:
    parser = argparse.ArgumentParser(description="Ruki Reflect raporu")
    parser.add_argument("--weekly", action="store_true", help="haftalik rapor (varsayilan)")
    parser.add_argument("--monthly", action="store_true", help="aylik rapor")
    parser.add_argument("--days", type=int, help="ozel donem uzunlugu (gun)")
    parser.add_argument("--from-backtest", action="store_true",
                        help="canli islem yoksa backtest islemleri uzerinde calis")
    parser.add_argument("--start", default="2021-01-01")
    parser.add_argument("--end", default="2026-09-01")
    parser.add_argument("--json", help="raporu bu dosyaya JSON olarak yaz")
    parser.add_argument("--env", default="paper")
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING, format="%(levelname)-7s %(message)s")
    config = load_config(cli_env=args.env, env={"RUKI_ENV": args.env})

    period_days = args.days or (30 if args.monthly else 7)
    title = "RUKI AYLIK RAPOR" if args.monthly else "RUKI HAFTALIK RAPOR"

    registry = build_default_registry()
    strategies = registry.enabled(config.strategies)
    strategy_regimes = {s.name: {r.value for r in s.active_regimes()} for s in registry.all()}

    universe = Universe.from_yaml()
    sectors = {t: universe.sector_of(t) or "unknown" for t in universe.tickers}

    get_engine()
    with session_scope() as session:
        from sqlalchemy import distinct, select

        from src.db.models import Candle

        tickers = [
            r[0] for r in session.execute(
                select(distinct(Candle.ticker)).where(Candle.timeframe == "1d")
            )
        ]
        start = datetime.strptime(args.start, "%Y-%m-%d").replace(tzinfo=UTC)
        end = datetime.strptime(args.end, "%Y-%m-%d").replace(tzinfo=UTC)
        data = {}
        for t in tickers:
            if t == "SPY":
                continue
            df = load_candles(session, t, "1d", start, end)
            if len(df) > 250:
                data[t] = df
        benchmark = load_candles(session, "SPY", "1d", start, end)

    if not data:
        log.error("veri yok — once scripts/download_history.py calistirin")
        return 1

    bt = BacktestEngine(
        config, strategies, MarketCalendar("NYSE"),
        BacktestConfig(initial_equity=config.capital.initial_equity_usd, solo_mode=True),
        sectors,
    )
    result = bt.run(data, benchmark if not benchmark.empty else None, start=start, end=end)

    if not result.trades:
        print("Reflect: analiz edilecek kapanmis islem yok.")
        return 0

    # Rapor donemi: son islemin kapanisi referans alinir.
    reference = max(t.closed_at for t in result.trades if t.closed_at)
    analyzer = ReflectAnalyzer(config)
    report = analyzer.analyze(
        trades=result.trades,
        equity_start=config.capital.initial_equity_usd,
        equity_end=result.metrics.final_equity,
        peak_equity=max(result.equity_curve) if result.equity_curve else config.capital.initial_equity_usd,
        reference=reference,
        period_days=period_days,
        strategy_regimes=strategy_regimes,
        days_since_last_change=None,
    )

    print(report.render(title))
    print()
    if report.clusters:
        print(report.clusters.render())
        print()
    if report.counterfactuals:
        print(report.counterfactuals.render())

    if args.json:
        Path(args.json).write_text(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
        print(f"\nJSON yazildi: {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
