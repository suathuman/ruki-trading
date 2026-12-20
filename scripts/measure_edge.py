#!/usr/bin/env python
"""Ham strateji edge olcumu (portfoy kisitlari olmadan).

Tek soruyu cevaplar: "Bu stratejinin pozitif beklenen degeri var mi?"
Cevap hayirsa hicbir pozisyon boyutlandirmasi onu kara ceviremez.

Kullanim:
    ruki measure_edge
    ruki measure_edge --strategies trend_breakout --max-bars 120
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.analysis.edge_lab import (  # noqa: E402
    build_cross_sectional_ranks,
    compare_strategies,
    compare_to_baseline,
    measure_edge,
    measure_random_baseline,
)
from src.config.loader import load_config  # noqa: E402
from src.data.historical import load_candles  # noqa: E402
from src.db.session import get_engine, session_scope  # noqa: E402
from src.strategies.base import build_default_registry  # noqa: E402

log = logging.getLogger("measure_edge")

# Bir ABD islem gununde (6.5 saat) kac mum var.
BARS_PER_DAY = {"1d": 1.0, "1h": 6.5, "30m": 13.0, "15m": 26.0, "5m": 78.0, "1m": 390.0}


def main() -> int:
    parser = argparse.ArgumentParser(description="Ruki ham edge olcumu")
    parser.add_argument("--strategies", help="virgullu; verilmezse hepsi")
    parser.add_argument("--max-symbols", type=int, default=200)
    parser.add_argument("--max-bars", type=int, default=60, help="maksimum tutma suresi (mum)")
    parser.add_argument(
        "--timeframe", default="1d",
        help="karar mumu: 1d (varsayilan) | 1h | 15m | 5m | 1m. "
             "Gun ici olcumde --warmup dusurulmeli, orneklem kisadir.",
    )
    parser.add_argument(
        "--warmup", type=int, default=None,
        help="gostergelerin isinmasi icin atlanacak mum sayisi "
             "(varsayilan: 1d icin 220, gun ici icin 60)",
    )
    parser.add_argument(
        "--min-bars", type=int, default=None,
        help="bir sembolun olcume girmesi icin gereken en az mum "
             "(varsayilan: warmup + 40)",
    )
    parser.add_argument("--detail", action="store_true", help="her strateji icin tam rapor")
    parser.add_argument("--env", default="paper")
    parser.add_argument(
        "--survivorship-free", action="store_true",
        help="point-in-time evren: dusen semboller de dahil (Bolum 15.2)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING, format="%(levelname)-7s %(message)s")
    config = load_config(cli_env=args.env, env={"RUKI_ENV": args.env})

    registry = build_default_registry()
    if args.strategies:
        names = [s.strip() for s in args.strategies.split(",")]
        strategies = [registry.get(n) for n in names]
        if any(s is None for s in strategies):
            log.error("bilinmeyen strateji")
            return 1
    else:
        strategies = registry.all()

    # Bir islem gununde kac mum var. SURE bazli maliyetler (finansman,
    # borc) gun cinsinden tahakkuk ettigi icin bu cevrim SART: 15dk
    # mumda 8 mumluk pozisyon 8 gun degil ~0.3 gundur.
    # 6.5 saatlik ABD seansi baz alinir.
    bars_per_day = BARS_PER_DAY.get(args.timeframe)
    if bars_per_day is None:
        log.error("bilinmeyen timeframe: %s (%s)", args.timeframe, ", ".join(BARS_PER_DAY))
        return 1

    intraday = args.timeframe != "1d"
    warmup = args.warmup if args.warmup is not None else (60 if intraday else 220)
    min_bars = args.min_bars if args.min_bars is not None else warmup + 40

    get_engine()
    with session_scope() as session:
        from sqlalchemy import distinct, select

        from src.db.models import Candle

        available = [
            r[0] for r in session.execute(
                select(distinct(Candle.ticker)).where(Candle.timeframe == args.timeframe)
            )
        ]
        if args.survivorship_free:
            from src.data.universe import Universe

            allowed = set(Universe.from_index_history().tickers)
            tickers = [t for t in available if t in allowed][: args.max_symbols]
            log.warning(
                "SURVIVORSHIP-SIZ evren: %d sembol (dusenler dahil)", len(tickers)
            )
        else:
            tickers = available[: args.max_symbols]
        data = {}
        for ticker in tickers:
            frame = load_candles(session, ticker, args.timeframe)
            if len(frame) >= min_bars:
                data[ticker] = frame

    if not data:
        log.error("veri yok")
        return 1

    print(
        f"{len(data)} sembol, mum {args.timeframe}, isinma {warmup}, "
        f"maksimum tutma {args.max_bars} mum "
        f"(~{args.max_bars / bars_per_day:.2f} islem gunu)"
    )
    if intraday:
        print(
            "  DIKKAT: gun ici olcum. Kesitsel siralama ve kazanc surprizi "
            "GUNLUK kavramlardir;\n  o baglama dayanan stratejiler "
            "(momentum_rank, earnings_drift) burada anlamli olcum vermez."
        )
    ranks = build_cross_sectional_ranks(data)
    print(f"kesitsel momentum siralamasi: {len(ranks)} sembol")

    # Kazanc surprizi baglami (earnings_drift icin). Yoksa o strateji
    # sinyal uretmez — uydurulmus SUE ile olcum yapilmaz.
    surprise_book = None
    surprise_path = Path(__file__).resolve().parents[1] / "data" / "earnings_surprises.json"
    if surprise_path.exists():
        from src.data.fundamentals import SurpriseBook

        from scripts.run_pead_study import load_surprises

        surprise_book = SurpriseBook()
        surprise_book.add_many(load_surprises(surprise_path))
        print(f"kazanc surprizi: {surprise_book.stats()['surprizler']:,} kayit")
    print()

    reports = []
    for strategy in strategies:
        report = measure_edge(
            strategy, data, config.cost, max_bars=args.max_bars,
            warmup=warmup, cross_sectional_ranks=ranks,
            surprise_book=surprise_book, bars_per_day=bars_per_day,
        )
        reports.append(report)
        if args.detail:
            print(report.render())
            print()

    print(compare_strategies(reports))

    # --- PLASEBO: rastgele giris ayni evrende ne uretiyor ---
    print()
    print("═" * 78)
    print("PLASEBO KONTROLU — rastgele giris, ayni evren, ayni cikis mantigi")
    print("═" * 78)
    if args.survivorship_free:
        print("  Evren POINT-IN-TIME (dusen semboller dahil) — survivorship duzeltilmis.")
        print("  Taban negatif cikmasi BEKLENIR: rastgele giris maliyetleri karsilamaz.")
    else:
        print("  Evren bugunun buyuk kapitalizasyonlulari; gecmise bakildiginda yapisal")
        print("  yukari egilim tasir (olculen bias: +0.0466R/islem).")
        print("  Temiz olcum icin --survivorship-free kullanin.")
    print("  Bir strateji bu tabani ASMIYORSA edge'i yoktur.")
    print()
    baseline = measure_random_baseline(
        data, config.cost, max_bars=args.max_bars,
        warmup=warmup, bars_per_day=bars_per_day,
    )
    print(f"  {baseline.strategy}: beklenti {baseline.expectancy_r:+.4f}R  "
          f"PF {baseline.profit_factor:.3f}  kazanma %{baseline.win_rate * 100:.1f}  n={baseline.n:,}")
    print()
    for report in sorted(reports, key=lambda r: -r.expectancy_r):
        if report.n < 30:
            continue
        print(compare_to_baseline(report, baseline))
        print()
    print("═" * 78)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
