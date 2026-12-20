#!/usr/bin/env python
"""Ruki Learn hatti (Bolum 16.2, adim 1-8).

    toplama -> cikarim -> tekillestirme -> detektor -> kitlesel backtest
    -> istatistiksel yargilama -> hayatta kalanlar / reddedilenler

Kullanim:
    ruki run_learn_pipeline --demo
    ruki run_learn_pipeline --sources data/sources/
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.config.loader import load_config  # noqa: E402
from src.data.historical import load_candles  # noqa: E402
from src.db.session import get_engine, session_scope  # noqa: E402
from src.learn.dedupe import dedupe_summary, deduplicate  # noqa: E402
from src.learn.detector_gen import generate_all  # noqa: E402
from src.learn.extract import extract_all  # noqa: E402
from src.learn.ingest import SourceIngester  # noqa: E402
from src.learn.validate import validate_all  # noqa: E402

log = logging.getLogger("learn")

# Bolum 16.1'in vurguladigi tipik iddialar — hattin ucтan uca kosmasi icin.
# Sayilar KASITLI olarak abartili: gercekten reddedilip reddedilmediklerini
# gormek istiyoruz.
DEMO_SOURCES = [
    ("blog:bull-flag", "public_blog", "Bull Flag Trading",
     "The bull flag is one of the most reliable continuation patterns. After a strong move up "
     "of more than 5% over 20 bars, price consolidates on declining volume for 5 to 15 bars. "
     "You buy the breakout of the consolidation high with volume confirmation. "
     "Target is 2x ATR, stop below the consolidation low. This works 70% of the time on the 15 minute chart."),
    ("blog:mean-reversion", "public_blog", "Mean Reversion Basics",
     "In a sideways market, when RSI drops below 30 and price touches the lower Bollinger band, "
     "you enter long. Exit at the middle band. Win rate of 65% in range bound conditions. "
     "Avoid this in strong trends where ADX is high."),
    ("blog:hns", "public_blog", "Head and Shoulders",
     "The head and shoulders pattern is the most accurate of all price action patterns. "
     "It reaches its target 85% of the time. Sell the neckline break, target the head height."),
    ("arxiv:demo", "academic_paper", "Technical Pattern Recognition",
     "We examine momentum and moving average crossover rules. Buy when the 21 EMA crosses above "
     "the 50 EMA with volume confirmation. Exit on the opposite cross. Results suggest marginal "
     "excess returns that may not survive transaction costs."),
    ("book:donchian", "owned_book", "Trend Following",
     "Enter long on a breakout above the 20 day high with volume above average. "
     "Trail the stop at 2 ATR. Trend following works in strong trends where ADX exceeds 25."),
    ("blog:squeeze", "public_blog", "Volatility Squeeze",
     "When Bollinger bands narrow and volume dries up, a big move is coming. "
     "Buy the breakout of the squeeze on the daily chart. Accuracy of 60%."),
]


def main() -> int:
    parser = argparse.ArgumentParser(description="Ruki Learn hatti")
    parser.add_argument("--demo", action="store_true", help="gomulu ornek kaynaklarla kos")
    parser.add_argument("--sources", help="kaynak dosyalari klasoru (.txt)")
    parser.add_argument("--source-type", default="public_blog")
    parser.add_argument("--max-symbols", type=int, default=60)
    parser.add_argument("--min-sample", type=int, help="config'i gecersiz kilar")
    parser.add_argument("--env", default="paper")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
    config = load_config(cli_env=args.env, env={"RUKI_ENV": args.env})

    # --- [1] TOPLAMA (yalnizca yasal kaynaklar) ---
    ingester = SourceIngester()
    if args.sources:
        folder = Path(args.sources)
        for path in sorted(folder.glob("*.txt")):
            ingester.add_local_file(path, args.source_type)
    if args.demo or not ingester.documents:
        for sid, stype, title, content in DEMO_SOURCES:
            ingester.add(sid, stype, title, content)
    print(f"[1] TOPLAMA: {len(ingester.documents)} kaynak — {ingester.stats()}")

    # --- [2] HIPOTEZ CIKARIMI ---
    specs = extract_all(ingester.documents)
    print(f"[2] CIKARIM: {len(specs)} ham iddia")

    # --- [3] TEKILLESTIRME ---
    clusters = deduplicate(specs)
    print(f"[3] {dedupe_summary(clusters, len(specs))}")

    # --- [4] DETEKTOR URETIMI ---
    detectors, failed = generate_all(clusters)
    print(f"\n[4] DETEKTOR: {len(detectors)} uretildi, {len(failed)} ifade edilemedi")
    for d in detectors:
        print(f"      {d.describe()}")
    for hypothesis, reason in failed:
        print(f"      [URETILMEDI] {reason}")

    if not detectors:
        print("\nTest edilecek detektor yok.")
        return 0

    # --- [5] KITLESEL BACKTEST ---
    get_engine()
    with session_scope() as session:
        from sqlalchemy import distinct, select

        from src.db.models import Candle

        tickers = [
            r[0] for r in session.execute(
                select(distinct(Candle.ticker)).where(Candle.timeframe == "1d")
            )
        ][: args.max_symbols]
        data = {}
        for t in tickers:
            df = load_candles(session, t, "1d")
            if len(df) > 260:
                data[t] = df

    print(f"\n[5] KITLESEL BACKTEST: {len(data)} sembol, tam maliyet dahil")

    learn_cfg = config.learn
    if args.min_sample:
        learn_cfg = learn_cfg.model_copy(update={"min_sample_per_hypothesis": args.min_sample})

    # --- [6-8] YARGILAMA + ARSIV ---
    report = validate_all(detectors, data, config.cost, learn_cfg)
    print()
    print(report.render())

    if report.survivors:
        print("\n[7] HAYATTA KALANLAR -> walk-forward -> shadow mode:")
        for v in report.survivors:
            print(f"      {v.name}: n={v.sample_size}, PF={v.profit_factor:.2f}")
        print("      NOT: hicbiri dogrudan canliya gitmez (Bolum 4, ikinci altin kural)")
    print("\n[8] REDDEDILENLER data/rejected_hypotheses.jsonl dosyasina yazildi")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
