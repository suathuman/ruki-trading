#!/usr/bin/env python
"""Tum aday sinyalleri ORTAK motorla olcer ve BAGIMSIZLIKLARINI raporlar.

Uc sinyal ailesi, uc farkli veri kaynagi, uc farkli mekanizma:

  1. MUHASEBE ANOMALILERI  (bilanco / degerleme)
     tahakkuklar, varlik buyumesi, net ihrac, brut karlilik

  2. ICERIDEN ALIMLAR      (SEC Form 4 / bilgi asimetrisi)
     kume alimi: ayni donemde birden fazla yoneticinin alim yapmasi

  3. KISA SATIS HACMI      (FINRA / bilgili akis)
     sembolun kendi gecmisine gore kisa hacim sapmasi

ASIL SORU SINYALLERIN KENDISI DEGIL, BAGIMSIZLIKLARI:
  target_seeker gosterdi ki portfoy Sharpe'i S·sqrt(k/(1+(k-1)rho))
  ile buyur ve rho>0 ise TAVAN vardir: S/sqrt(rho). Yani birbirine
  benzeyen on sinyal, bagimsiz iki sinyalden daha kotudur.

Kullanim:
    ruki measure_signals
    ruki measure_signals --horizon 21
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from src.analysis.signal_lab import (  # noqa: E402
    correlation_matrix, header, measure_signal,
)

log = logging.getLogger("sinyal")
DATA = Path(__file__).resolve().parents[1] / "data"

MAX_ANOMALY_STALENESS_DAYS = 460
INSIDER_WINDOW_DAYS = 90
INSIDER_MIN_VALUE = 25_000.0


def load_prices() -> dict:
    from sqlalchemy import select

    from src.db.models import Candle
    from src.db.session import session_scope

    series: dict[str, list] = defaultdict(list)
    with session_scope() as session:
        rows = session.execute(
            select(Candle.ticker, Candle.ts, Candle.close)
            .where(Candle.timeframe == "1d")
            .order_by(Candle.ticker, Candle.ts)
        ).all()
    for ticker, ts, close in rows:
        series[ticker].append((ts.date(), float(close)))
    return {
        t: ([d for d, _ in rows], np.array([c for _, c in rows]))
        for t, rows in series.items()
        if len(rows) > 100
    }


def month_ends(start: date, end: date) -> list[date]:
    """Aylik dengeleme tarihleri."""
    out, current = [], date(start.year, start.month, 1)
    while current <= end:
        following = date(
            current.year + (current.month == 12),
            (current.month % 12) + 1, 1,
        )
        out.append(following - timedelta(days=1))
        current = following
    return [d for d in out if start <= d <= end]


# --- 1. Muhasebe anomalileri -------------------------------------------


def anomaly_providers(path: Path) -> dict:
    """Her anomali icin tarih -> {ticker: skor} saglayicisi."""
    from src.analysis.anomalies import ANOMALY_DIRECTION

    if not path.exists():
        return {}
    rows = json.loads(path.read_text())

    by_name: dict[str, list] = defaultdict(list)
    for row in rows:
        by_name[row["name"]].append(row)

    providers = {}
    for name, entries in by_name.items():
        direction = ANOMALY_DIRECTION.get(name, 1)
        prepared = [
            (date.fromisoformat(e["known_at"]), date.fromisoformat(e["as_of"]),
             e["ticker"], e["value"] * direction)
            for e in entries
        ]
        prepared.sort(key=lambda x: x[0])

        def provider(when: date, _rows=prepared) -> dict[str, float]:
            # Her sembolun `when` tarihinde BILINEN en guncel degeri,
            # bayat olmayanlar.
            latest: dict[str, tuple[date, float]] = {}
            for known_at, as_of, ticker, value in _rows:
                if known_at > when:
                    break
                if (when - as_of).days > MAX_ANOMALY_STALENESS_DAYS:
                    continue
                latest[ticker] = (as_of, value)
            return {t: v for t, (_, v) in latest.items()}

        providers[name] = provider
    return providers


# --- 2. Iceriden alimlar -----------------------------------------------


def insider_provider(path: Path, universe: set[str]):
    """Kume alimi skoru: son 90 gunde kac FARKLI yonetici alim yapti.

    Tek bir kisinin alimi kisisel olabilir (miras, bonus, inanc).
    Birden fazla kisinin AYNI donemde alim yapmasi ortak bir bilgiye
    isaret eder — literaturdeki en guclu bulgu budur.

    Skor sifir olan semboller de dondurulur: kesitsel karsilastirma
    "alim olan" ile "alim olmayan" arasindadir.
    """
    from src.data.insider import is_plausible

    if not path.exists():
        return None
    rows = [r for r in json.loads(path.read_text()) if is_plausible(r)]
    rows = [r for r in rows if r["ticker"] in universe and r["value_usd"] >= INSIDER_MIN_VALUE]
    rows.sort(key=lambda r: r["filed_date"])

    filed = [date.fromisoformat(r["filed_date"]) for r in rows]

    def provider(when: date) -> dict[str, float]:
        window_start = when - timedelta(days=INSIDER_WINDOW_DAYS)
        # SUNULMA tarihi belirleyicidir: piyasa bilgiyi ancak
        # dosyalama yayinlandiginda gorur, islem gununde degil.
        buyers: dict[str, set] = defaultdict(set)
        senior: dict[str, bool] = defaultdict(bool)
        for i, row in enumerate(rows):
            day = filed[i]
            if day > when:
                break
            if day < window_start:
                continue
            buyers[row["ticker"]].add(row["insider"])
            title = (row["title"] or "").lower()
            if any(k in title for k in ("chief executive", "ceo", "chief financial", "cfo", "president")):
                senior[row["ticker"]] = True

        scores = {t: 0.0 for t in universe}
        for ticker, names in buyers.items():
            scores[ticker] = len(names) + (1.0 if senior[ticker] else 0.0)
        return scores

    return provider


# --- 3. 13F kurumsal ----------------------------------------------------


def institutional_providers(path: Path, universe: set[str]):
    """Iki sinyal: kurumsal birikim ve kurumsal opsiyon yonu.

    45 GUNLUK GECIKME KRITIK:
      13F, ceyrek bitiminden 45 gun sonra yayinlanir. `filed_date`
      kullanilir, `period_end` DEGIL. Donem sonunu kullanmak, henuz
      yayinlanmamis bir raporu okuyabildigimizi varsaymaktir ve
      backtest'i tamamen uydurma yapar.
    """
    from src.data.institutional import (
        QuarterSnapshot, accumulation_score, option_skew,
    )

    if not path.exists():
        return {}
    payload = json.loads(path.read_text())
    cusip_map = {t: c for t, c in payload["cusip_map"].items() if t in universe}
    if not cusip_map:
        return {}

    snapshots = []
    for raw in payload["snapshots"]:
        snapshot = QuarterSnapshot(
            period_end=date.fromisoformat(raw["period_end"]),
            filed_date=date.fromisoformat(raw["filed_date"]),
        )
        snapshot.holders.update(raw["holders"])
        snapshot.shares.update(raw["shares"])
        snapshot.puts.update(raw["puts"])
        snapshot.calls.update(raw["calls"])
        snapshots.append(snapshot)
    snapshots.sort(key=lambda s: s.filed_date)

    def visible(when: date) -> list:
        return [s for s in snapshots if s.filed_date <= when]

    def accumulation(when: date) -> dict[str, float]:
        seen = visible(when)
        if len(seen) < 2:
            return {}
        current, previous = seen[-1], seen[-2]
        out = {}
        for ticker, cusip in cusip_map.items():
            score = accumulation_score(current, previous, cusip)
            if score is not None:
                out[ticker] = score
        return out

    def options(when: date) -> dict[str, float]:
        seen = visible(when)
        if not seen:
            return {}
        current = seen[-1]
        out = {}
        for ticker, cusip in cusip_map.items():
            skew = option_skew(current, cusip)
            if skew is not None:
                out[ticker] = skew
        return out

    return {"kurumsal_birikim": accumulation, "kurumsal_opsiyon": options}


# --- 4. Kisa satis hacmi ------------------------------------------------


def short_volume_provider(path: Path):
    """Kisa hacim sapmasi. Yuksek kisa akisi -> DUSUK getiri beklenir
    (Boehmer ve dig. 2008), bu yuzden skor NEGATIF isaretlenir."""
    from src.data.short_volume import ShortVolumeBook, ShortVolumeDay

    if not path.exists():
        return None
    raw = json.loads(path.read_text())
    book = ShortVolumeBook()
    for ticker, entries in raw.items():
        book.add_many([
            ShortVolumeDay(ticker, date.fromisoformat(d), float(sv), float(tv))
            for d, sv, tv in entries
        ])
    book.sort()

    def provider(when: date) -> dict[str, float]:
        out = {}
        for ticker in book.series:
            z = book.z_score(ticker, when)
            if z is not None:
                # Yuksek kisa akisi kotu beklenti -> skor negatiflenir.
                out[ticker] = -z
        return out

    return provider


def main() -> int:
    parser = argparse.ArgumentParser(description="Tum aday sinyalleri olc")
    parser.add_argument("--horizon", type=int, default=63)
    parser.add_argument("--quantile", type=float, default=0.2)
    parser.add_argument("--start", default="2021-01-01")
    parser.add_argument("--end", default="2026-06-01")
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING)

    prices = load_prices()
    universe_file = DATA / "expanded_universe.json"
    universe = set(json.loads(universe_file.read_text())) if universe_file.exists() else set(prices)
    universe &= set(prices)

    dates = month_ends(date.fromisoformat(args.start), date.fromisoformat(args.end))

    print("=" * 96)
    print(f"ADAY SINYALLER — uzun/kisa, {args.horizon} gun, plasebo kontrollu")
    print("=" * 96)
    print()
    print(f"  evren: {len(universe):,} sembol   fiyat serisi: {len(prices):,}   "
          f"dengeleme: {len(dates)} ay")
    print()
    print(header())

    results = []

    for name, provider in sorted(anomaly_providers(DATA / "anomaly_values.json").items()):
        r = measure_signal(name, dates, provider, prices, args.horizon, args.quantile)
        results.append(r)
        print(r.render() if r.n_periods else f"  {name:<26} yeterli gozlem yok")

    insider = insider_provider(DATA / "insider_buys.json", universe)
    if insider:
        # Olay tabanli: esik >= 2 alici (kume alimi).
        r = measure_signal(
            "iceriden_kume_alimi", dates, insider, prices,
            args.horizon, args.quantile, long_only_threshold=2.0,
        )
        results.append(r)
        print(r.render() if r.n_periods else "  iceriden_kume_alimi        yeterli gozlem yok")

    for name, provider in institutional_providers(
        DATA / "institutional.json", universe
    ).items():
        r = measure_signal(name, dates, provider, prices, args.horizon, args.quantile)
        results.append(r)
        print(r.render() if r.n_periods else f"  {name:<26} yeterli gozlem yok")

    short = short_volume_provider(DATA / "short_volume.json")
    if short:
        r = measure_signal(
            "kisa_hacim_sapmasi", dates, short, prices, args.horizon, args.quantile
        )
        results.append(r)
        print(r.render() if r.n_periods else "  kisa_hacim_sapmasi         yeterli gozlem yok")

    usable = [r for r in results if r.n_periods > 5]
    n_tests = len(usable)

    print()
    print("  " + "-" * 92)
    print(f"  {n_tests} sinyal test edildi -> Bonferroni esigi t > "
          f"{2.0 + 0.5 * np.log2(max(n_tests, 1)):.2f}")
    passed = [r for r in usable if r.is_significant(n_tests)]
    if passed:
        print()
        print("  ESIGI GECENLER:")
        for r in passed:
            print(f"    {r.name}: t(pls)={r.t_vs_placebo:.2f}, Sharpe={r.sharpe:.2f}")
    else:
        print("  Hicbir sinyal Bonferroni esigini gecmedi.")

    _report_independence(usable)
    return 0


def _report_independence(results: list) -> None:
    if len(results) < 2:
        return
    matrix, names = correlation_matrix(results)

    print()
    print("=" * 96)
    print("BAGIMSIZLIK — asil soru")
    print("=" * 96)
    print()
    print(f"  {'':<26}" + "".join(f"{n[:11]:>13}" for n in names))
    for i, name in enumerate(names):
        print(f"  {name:<26}" + "".join(f"{matrix[i, j]:>13.2f}" for j in range(len(names))))

    off = [abs(matrix[i, j]) for i in range(len(names)) for j in range(len(names)) if i < j]
    if not off:
        return
    mean_rho = float(np.mean(off))
    best = max((r.sharpe for r in results), default=0.0)

    print()
    print(f"  Ortalama mutlak korelasyon: {mean_rho:.3f}")
    print(f"  En iyi tek sinyal Sharpe  : {best:.2f}")
    if best > 0 and mean_rho > 0:
        from src.analysis.target_seeker import portfolio_sharpe, sharpe_for_target

        ceiling = best / np.sqrt(mean_rho)
        print(f"  Bu korelasyonla TAVAN     : {ceiling:.2f}")
        for k in (4, 10, 20, 50):
            print(f"    {k:>2} sinyalle: {portfolio_sharpe(best, k, mean_rho):.2f}")
        print()
        need = sharpe_for_target(10.0).required_sharpe
        print(f"  Aylik 10x icin gereken    : {need:.2f}")
        print(f"  {'ULASILABILIR' if ceiling >= need else 'TAVAN YETERSIZ'}")
    print("=" * 96)


if __name__ == "__main__":
    raise SystemExit(main())
