#!/usr/bin/env python
"""Shadow mode — sinyalleri KAYDEDER, islem YAPMAZ (Bolum 16.2 adim 7).

NEDEN: earnings_drift dort kapidan ucunu gecti ama COKLU TEST
duzeltmesinde kaldi. Bonferroni cezasi "daha iyi istatistik" ile
asilamaz — ceza ARAMADAN kaynaklanir. Tek mesru cozum ARANMAMIS VERI.

Bu betik her gun kosar:
  1. Olgunlasan sinyalleri isler (5 gun dolduysa sonucu kaydeder)
  2. Bugunun yeni sinyallerini kaydeder
  3. Taze orneklemi degerlendirir

crontab:
    0 23 * * 1-5 cd /opt/ruki && .venv/bin/ruki run_shadow

Kullanim:
    ruki run_shadow
    ruki run_shadow --report
    ruki run_shadow --backfill 2024-01-01   # tarihsel doldurma
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd  # noqa: E402

from src.config.loader import load_config  # noqa: E402
from src.core.types import MarketContext  # noqa: E402
from src.data.fundamentals import SurpriseBook  # noqa: E402
from src.data.historical import load_candles  # noqa: E402
from src.data.universe import Universe  # noqa: E402
from src.db.session import get_engine, session_scope  # noqa: E402
from src.features.indicators import decision_frame  # noqa: E402
from src.features.regime import detect_regime, ema_aligned  # noqa: E402
from src.shadow.recorder import ShadowSignal, make_signal_id  # noqa: E402
from src.shadow.store import ShadowStore  # noqa: E402
from src.strategies.base import build_default_registry  # noqa: E402
from src.utils.timeutils import UTC  # noqa: E402

log = logging.getLogger("shadow")

# Shadow mode'da izlenen stratejiler. Config'te `enabled` olmalari
# GEREKMEZ — shadow mode zaten canliya gitmeyen bir gozlem katmanidir.
SHADOW_STRATEGIES = ["earnings_drift"]

REQUIRED_SAMPLE = 100
"""Taze orneklemde karar icin gereken minimum olgunlasmis sinyal.

Bolum 16.2 hipotezler icin 200 istiyor; burada 100 kullaniliyor cunku
bu orneklemde ARAMA YAPILMIYOR — tek bir onceden sabitlenmis hipotez
test ediliyor ve coklu test duzeltmesi gerekmiyor."""


def _f(value):  # noqa: ANN001, ANN202
    return None if value is None or pd.isna(value) else float(value)


def build_context(ticker: str, frame: pd.DataFrame, as_of: date, book: SurpriseBook):  # noqa: ANN201
    """Belirli bir GUN icin karar baglami.

    `as_of` gunune kadarki veriyle kurulur; sonraki mumlar KESILIR.
    Backfill sirasinda bu sart — aksi halde gelecegi goren bir shadow
    kaydi uretilir ve tum orneklem degersiz olur.
    """
    cut = frame[pd.to_datetime(frame["ts"], utc=True).dt.date <= as_of]
    if len(cut) < 230:
        return None

    decision = decision_frame(cut)
    row = decision.iloc[-1]
    if pd.isna(row.get("atr_14")) or pd.isna(row.get("prev_close")):
        return None

    regime = detect_regime(
        adx=_f(row.get("adx")),
        atr_percentile=_f(row.get("atr_percentile")),
        ema_stack_aligned=ema_aligned(
            _f(row.get("ema_9")), _f(row.get("ema_21")), _f(row.get("ema_50"))
        ),
        bb_width=_f(row.get("bb_width")),
    )

    extras: dict = {}
    for offset in range(0, 4):
        surprise = book.nearest(ticker, as_of - timedelta(days=offset), window_days=0)
        if surprise is not None:
            extras = {"sue": surprise.sue, "days_since_filing": offset}
            break

    return MarketContext(
        ticker=ticker,
        ts=datetime(as_of.year, as_of.month, as_of.day, tzinfo=UTC),
        decision=row,
        regime=regime.regime,
        reference_price=float(cut["close"].iloc[-1]),
        extras=extras,
    )


def mature_pending(store: ShadowStore, data: dict[str, pd.DataFrame], as_of: date) -> int:
    """Olgunlasma zamani gelmis sinyallerin sonucunu isler."""
    matured = 0
    for record in store.pending(datetime(as_of.year, as_of.month, as_of.day, tzinfo=UTC)):
        frame = data.get(record.ticker)
        if frame is None:
            continue
        days = pd.to_datetime(frame["ts"], utc=True).dt.date
        after = frame[days > record.recorded_at.date()]
        if len(after) < record.max_holding_days:
            continue

        window = after.head(int(record.max_holding_days))
        exit_price = float(window["close"].iloc[-1])
        exit_reason = "time"

        # Stop mum ici tetiklendi mi? (kotumser: stop once)
        sign = 1 if record.direction == "long" else -1
        for _, bar in window.iterrows():
            hit = (bar["low"] <= record.stop_price) if sign > 0 else (bar["high"] >= record.stop_price)
            if hit:
                exit_price, exit_reason = record.stop_price, "stop"
                break

        record.mature(exit_price, exit_reason,
                      at=datetime(as_of.year, as_of.month, as_of.day, tzinfo=UTC))
        store.update(record)
        matured += 1
    return matured


def record_day(
    store: ShadowStore, strategies: list, data: dict, book: SurpriseBook,
    as_of: date, is_backfill: bool = False,
) -> int:
    """Bir gunun sinyallerini kaydeder."""
    new_records = []
    for ticker, frame in data.items():
        ctx = build_context(ticker, frame, as_of, book)
        if ctx is None:
            continue
        for strategy in strategies:
            try:
                signal = strategy.evaluate(ctx)
            except Exception:  # noqa: BLE001
                log.exception("%s / %s degerlendirilemedi", strategy.name, ticker)
                continue
            if signal is None:
                continue
            new_records.append(
                ShadowSignal(
                    signal_id=make_signal_id(signal, ctx.ts),
                    strategy=signal.strategy,
                    strategy_version=signal.strategy_version,
                    ticker=signal.ticker,
                    direction=signal.direction.value,
                    recorded_at=ctx.ts,
                    entry_price=signal.entry_price,
                    stop_price=signal.stop_price,
                    target_price=signal.target_price,
                    confidence=signal.confidence,
                    max_holding_days=signal.max_holding_days or 5.0,
                    regime=signal.regime.value,
                    features=signal.features,
                    neden_calismali=signal.rationale.neden_calismali,
                    neden_yanilmis_olurum=signal.rationale.neden_yanilmis_olurum,
                    is_backfill=is_backfill,
                )
            )
    return store.append_many(new_records)


def main() -> int:
    parser = argparse.ArgumentParser(description="Ruki shadow mode")
    parser.add_argument("--report", action="store_true", help="yalnizca rapor")
    parser.add_argument("--backfill", help="bu tarihten bugune kadar doldur (YYYY-MM-DD)")
    parser.add_argument("--strategies", default=",".join(SHADOW_STRATEGIES))
    parser.add_argument("--required-sample", type=int, default=REQUIRED_SAMPLE)
    parser.add_argument("--store", type=Path)
    parser.add_argument(
        "--include-backfill", action="store_true",
        help="TANI AMACLI: geriye donuk kayitlari da goster. Bu sayilar "
             "coklu test sorununu COZMEZ; karar icin kullanilamaz.",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)-7s %(message)s")
    store = ShadowStore(args.store)

    if args.report:
        for name in args.strategies.split(","):
            print(store.evaluate(name.strip(), args.required_sample).render())
            print()
            if args.include_backfill:
                backfilled = store.evaluate(name.strip(), args.required_sample, include_backfill=True)
                print("  [TANI — backfill DAHIL, karar icin KULLANILAMAZ]")
                print(f"    n={backfilled.n}  beklenti {backfilled.expectancy_r:+.4f}R  "
                      f"t={backfilled.t_stat:+.2f}  PF {backfilled.profit_factor:.3f}")
                print()
        print("depo:", store.stats())
        return 0

    load_config(cli_env="paper", env={"RUKI_ENV": "paper"})
    registry = build_default_registry()
    strategies = [registry.get(n.strip()) for n in args.strategies.split(",")]
    if any(s is None for s in strategies):
        log.error("bilinmeyen strateji: %s", args.strategies)
        return 1

    surprise_path = Path(__file__).resolve().parents[1] / "data" / "earnings_surprises.json"
    if not surprise_path.exists():
        log.error("kazanc surprizi verisi yok: %s", surprise_path)
        return 1
    from scripts.run_pead_study import load_surprises

    book = SurpriseBook()
    book.add_many(load_surprises(surprise_path))

    allowed = set(Universe.from_index_history().tickers)
    get_engine()
    with session_scope() as session:
        from sqlalchemy import distinct, select

        from src.db.models import Candle

        tickers = [
            r[0] for r in session.execute(
                select(distinct(Candle.ticker)).where(Candle.timeframe == "1d")
            )
        ]
        data = {}
        for ticker in tickers:
            if ticker not in allowed:
                continue
            frame = load_candles(session, ticker, "1d")
            if len(frame) > 260:
                data[ticker] = frame

    log.info("%d sembol, %d surpriz kaydi", len(data), book.stats()["surprizler"])

    if args.backfill:
        start = datetime.strptime(args.backfill, "%Y-%m-%d").date()
        all_days = sorted({
            d for frame in data.values()
            for d in pd.to_datetime(frame["ts"], utc=True).dt.date
            if d >= start
        })
        log.warning(
            "BACKFILL: %d gun. NOT — bu veri PEAD aramasinda KULLANILDI, "
            "yani coklu test sorununu COZMEZ. Yalnizca boru hattini dogrular.",
            len(all_days),
        )
        recorded = matured = 0
        for i, day in enumerate(all_days, 1):
            matured += mature_pending(store, data, day)
            recorded += record_day(store, strategies, data, book, day, is_backfill=True)
            if i % 50 == 0:
                log.info("[%d/%d] %s: %d kayit, %d olgun", i, len(all_days), day, recorded, matured)
        log.info("backfill bitti: %d sinyal kaydedildi, %d olgunlasti", recorded, matured)
    else:
        today = date.today()
        matured = mature_pending(store, data, today)
        recorded = record_day(store, strategies, data, book, today)
        log.info("%s: %d yeni sinyal, %d olgunlasan", today, recorded, matured)

    print()
    for strategy in strategies:
        print(store.evaluate(strategy.name, args.required_sample).render())
        print()
        if args.include_backfill:
            backfilled = store.evaluate(strategy.name, args.required_sample, include_backfill=True)
            print("  [TANI — backfill DAHIL, karar icin KULLANILAMAZ]")
            print(f"    n={backfilled.n}  beklenti {backfilled.expectancy_r:+.4f}R  "
                  f"t={backfilled.t_stat:+.2f}  PF {backfilled.profit_factor:.3f}")
            print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
