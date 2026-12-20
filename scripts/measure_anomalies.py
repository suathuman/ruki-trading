#!/usr/bin/env python
"""Muhasebe anomalilerini GERCEK fiyatlarla olcer — plasebo kontrollu.

AMAC: earnings_drift ile BAGIMSIZ bir sinyal var mi?

YONTEM (kesitsel uzun/kisa):
  Her yeniden dengeleme tarihinde, o tarihte BILINEN anomali degerleriyle
  tum sirketler siralanir. Ust %20 alinir, alt %20 satilir ve ileriye
  donuk getiri olculur. Uzun-kisa fark, anomalinin ham getirisidir.

  Uzun-kisa yapisi PIYASA YONUNU NOTRLER: her iki taraf da ayni
  piyasada oldugu icin genel yukselis (ve survivorship bias) buyuk
  olcude sadelesir. Bu, tek yonlu bir olcumun yapamayacagi seydir.

PLASEBO (sart):
  Ayni tarihlerde, ayni sayida sirket, RASTGELE secilerek ayni islem
  yapilir. Anomali plaseboyu asmiyorsa olculen fark anomaliye ait
  degildir.

LOOK-AHEAD DISIPLINI:
  Siralama yalnizca `known_at <= dengeleme tarihi` olan degerlerle
  yapilir. Getiri, dengeleme tarihinden SONRAKI seansta baslar.
  Tarih eslemesi `session_lookup` uzerinden yapilir (naif ileri bakis
  bu projede uc kez hata uretti).
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from src.utils.session_lookup import session_index  # noqa: E402

log = logging.getLogger("anomali")

MAX_STALENESS_DAYS = 460
"""Bir anomali degeri, mali donem sonundan sonra en fazla bu kadar
tasinir. Gecikmis yillik raporu kapsar (365 + ~3 ay tampon) ama
raporlamayi birakmis sirketi yillarca siralamada tutmaz."""
DATA = Path(__file__).resolve().parents[1] / "data" / "anomaly_values.json"


def load_prices() -> dict[str, tuple[list[date], np.ndarray]]:
    """DB'den gunluk kapanislar: ticker -> (tarihler, kapanislar)."""
    from sqlalchemy import select

    from src.db.models import Candle
    from src.db.session import session_scope

    series: dict[str, list[tuple[date, float]]] = defaultdict(list)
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


def forward_return(
    prices: dict[str, tuple[list[date], np.ndarray]],
    ticker: str, when: date, horizon_days: int,
) -> float | None:
    """Dengeleme tarihinden SONRAKI seanstan baslayan ileriye donuk getiri."""
    entry = prices.get(ticker)
    if entry is None:
        return None
    dates, closes = entry
    lookup = {d: i for i, d in enumerate(dates)}

    start = session_index(lookup, when)
    if start is None:
        return None
    # Bilginin sunuldugu gun degil, SONRAKI seansta girilir.
    start += 1
    end = start + horizon_days
    if end >= len(closes) or start >= len(closes):
        return None
    if closes[start] <= 0:
        return None
    return float(closes[end] / closes[start] - 1)


def newey_west_t(values: np.ndarray, lags: int) -> float:
    """ORTUSEN gozlemler icin duzeltilmis t-istatistigi (Newey-West 1987).

    NEDEN SART:
      252 gunluk getiriyi 21 gunde bir olcunce ardisik gozlemler
      birbirinin 11/12'sini PAYLASIR. Bunlar bagimsiz gozlem degildir
      ama naif t-istatistigi oyle sayar ve standart hatayi ~sqrt(12)
      kat kucultur.

      Olculen ornek: tahakkuk anomalisi 252 gunde naif t=3.34 verdi ve
      Bonferroni'yi gecmis GORUNDU. Duzeltilince gecmiyor. Bu duzeltme
      olmadan sahte bir kesif rapor edilecekti.

    Newey-West, otokorelasyonu hesaba katarak varyansi buyutur:

        var_NW = gamma_0 + 2 * sum_k (1 - k/(L+1)) * gamma_k

    L (lag), ortusme derecesi kadar secilir: ufuk / dengeleme araligi.
    """
    n = len(values)
    if n < 3:
        return 0.0
    mean = values.mean()
    deviations = values - mean
    gamma_0 = float(deviations @ deviations) / n
    variance = gamma_0

    for k in range(1, min(lags, n - 1) + 1):
        gamma_k = float(deviations[k:] @ deviations[:-k]) / n
        weight = 1 - k / (lags + 1)
        variance += 2 * weight * gamma_k

    if variance <= 0:
        return 0.0
    return float(mean / np.sqrt(variance / n))


def measure(
    observations: list[dict], prices: dict, name: str,
    horizon_days: int = 63, quantile: float = 0.2, min_names: int = 20,
    rebalance_every_days: int = 21,
) -> dict:
    """Bir anomali icin uzun-kisa getiri olcumu."""
    from src.analysis.anomalies import ANOMALY_DIRECTION

    direction = ANOMALY_DIRECTION[name]
    rows = [o for o in observations if o["name"] == name]
    if not rows:
        return {"name": name, "n_periods": 0}

    # Tarih -> o tarihte bilinen en guncel deger (ticker basina).
    # Deger, ait oldugu mali donemle birlikte tasinir; BAYATLIK kontrolu
    # icin gerekli (bkz. asagida).
    by_date: dict[date, dict[str, tuple[float, date]]] = defaultdict(dict)
    for row in rows:
        by_date[date.fromisoformat(row["known_at"])][row["ticker"]] = (
            row["value"], date.fromisoformat(row["as_of"])
        )

    all_dates = sorted(by_date)
    if not all_dates:
        return {"name": name, "n_periods": 0}

    # Her sirketin en guncel bilinen degerini tasiyan yuruyen durum.
    # (deger, mali donem sonu) — ikincisi bayatlik kontrolu icin.
    current: dict[str, tuple[float, date]] = {}
    long_short: list[float] = []
    long_only: list[float] = []
    short_only: list[float] = []
    placebo: list[float] = []
    rng = np.random.default_rng(17)
    last_rebalance: date | None = None

    for day in all_dates:
        current.update(by_date[day])
        if last_rebalance and (day - last_rebalance).days < rebalance_every_days:
            continue

        # BAYAT DEGER ELENIR. Sirket raporlamayi biraktiysa (satin alindi,
        # borsadan cikti, formati degistirdi) son degeri sonsuza kadar
        # tasimak, o sirketi yillarca ayni dilimde tutar ve siralamayi
        # bozar. 15 ay, gecikmis yillik raporu kapsayacak kadar genis.
        fresh = {
            t: value for t, (value, as_of) in current.items()
            if (day - as_of).days <= MAX_STALENESS_DAYS
        }
        if len(fresh) < min_names:
            continue

        # Yon normalize: buyuk = beklentiye gore iyi.
        ranked = sorted(fresh.items(), key=lambda kv: kv[1] * direction)
        k = max(1, int(len(ranked) * quantile))
        shorts = [t for t, _ in ranked[:k]]     # en kotu
        longs = [t for t, _ in ranked[-k:]]     # en iyi

        long_returns = [
            r for r in (forward_return(prices, t, day, horizon_days) for t in longs)
            if r is not None
        ]
        short_returns = [
            r for r in (forward_return(prices, t, day, horizon_days) for t in shorts)
            if r is not None
        ]
        if len(long_returns) < k // 2 or len(short_returns) < k // 2:
            continue
        if not long_returns or not short_returns:
            continue

        long_mean = float(np.mean(long_returns))
        short_mean = float(np.mean(short_returns))
        long_short.append(long_mean - short_mean)
        long_only.append(long_mean)
        short_only.append(short_mean)

        # PLASEBO: ayni tarih, ayni buyuklukte RASTGELE iki grup.
        # Havuz `fresh` olmali — plasebo, anomalinin secebilecegi
        # sirketlerin AYNISINDAN secmeli, yoksa karsilastirma bozulur.
        pool = list(fresh)
        if len(pool) >= 2 * k:
            picks = rng.permutation(len(pool))
            fake_long = [pool[i] for i in picks[:k]]
            fake_short = [pool[i] for i in picks[k : 2 * k]]
            fl = [r for r in (forward_return(prices, t, day, horizon_days) for t in fake_long) if r is not None]
            fs = [r for r in (forward_return(prices, t, day, horizon_days) for t in fake_short) if r is not None]
            if fl and fs:
                placebo.append(float(np.mean(fl)) - float(np.mean(fs)))

        last_rebalance = day

    if not long_short:
        return {"name": name, "n_periods": 0}

    values = np.array(long_short)
    placebo_values = np.array(placebo) if placebo else np.array([0.0])

    # t-istatistigi: ortalama / standart hata.
    t_stat = (
        float(values.mean() / (values.std(ddof=1) / np.sqrt(len(values))))
        if len(values) > 1 and values.std(ddof=1) > 0 else 0.0
    )

    # ORTUSME DUZELTMESI. Ufuk, dengeleme araligindan buyukse ardisik
    # gozlemler bagimsiz DEGILDIR ve naif t sisirilmistir.
    overlap = max(1, round(horizon_days / rebalance_every_days))
    t_newey_west = newey_west_t(values, lags=overlap - 1) if overlap > 1 else t_stat
    # Plaseboya karsi t: iki ortalamanin farki.
    if len(placebo_values) > 1 and placebo_values.std(ddof=1) > 0 and len(values) > 1:
        se = np.sqrt(
            values.std(ddof=1) ** 2 / len(values)
            + placebo_values.std(ddof=1) ** 2 / len(placebo_values)
        )
        t_vs_placebo = float((values.mean() - placebo_values.mean()) / se) if se > 0 else 0.0
    else:
        t_vs_placebo = 0.0

    # Plaseboya karsi t de ayni ortusmeden etkilenir; farkin serisi
    # uzerinden Newey-West uygulanir.
    if len(placebo_values) == len(values) and overlap > 1:
        t_vs_placebo = newey_west_t(values - placebo_values, lags=overlap - 1)
    elif overlap > 1:
        t_vs_placebo = t_vs_placebo / np.sqrt(overlap)

    periods_per_year = 252 / horizon_days
    sharpe = (
        float(values.mean() / values.std(ddof=1) * np.sqrt(periods_per_year))
        if len(values) > 1 and values.std(ddof=1) > 0 else 0.0
    )

    return {
        "name": name,
        "n_periods": len(values),
        "mean_long_short": float(values.mean()),
        "mean_long": float(np.mean(long_only)),
        "mean_short": float(np.mean(short_only)),
        "t_stat": t_stat,
        "t_newey_west": t_newey_west,
        "overlap": overlap,
        "placebo_mean": float(placebo_values.mean()),
        "t_vs_placebo": t_vs_placebo,
        "sharpe": sharpe,
        "hit_rate": float((values > 0).mean()),
        "series": values.tolist(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Muhasebe anomalilerini olc")
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--horizon", type=int, default=63, help="ileriye donuk gun")
    parser.add_argument("--quantile", type=float, default=0.2)
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING, format="%(levelname)-7s %(message)s")

    if not args.data.exists():
        print(f"Veri yok: {args.data}")
        print("Once calistirin: ruki download_anomalies")
        return 1

    observations = json.loads(args.data.read_text())
    prices = load_prices()

    print("=" * 96)
    print(f"MUHASEBE ANOMALILERI — uzun/kisa, {args.horizon} gun, plasebo kontrollu")
    print("=" * 96)
    print()
    print(f"  {len(observations):,} gozlem, {len(prices)} sembolde fiyat verisi")
    print(f"  Ust/alt %{args.quantile * 100:.0f} dilim, {args.horizon} gunluk tutma")
    print()
    print(f"  {'anomali':<22} {'donem':>6} {'ortus':>6} {'uzun-kisa':>10} "
          f"{'t(naif)':>8} {'t(NW)':>7} {'t(pls)':>8} {'Sharpe':>8}")
    print("  " + "-" * 86)

    from src.analysis.anomalies import ANOMALY_FUNCTIONS

    results = []
    for name in ANOMALY_FUNCTIONS:
        r = measure(observations, prices, name, args.horizon, args.quantile)
        results.append(r)
        if r["n_periods"] == 0:
            print(f"  {name:<22} {'--':>6}  yeterli gozlem yok")
            continue
        print(
            f"  {name:<22} {r['n_periods']:>6} {r['overlap']:>5}x "
            f"%{r['mean_long_short'] * 100:>8.3f} {r['t_stat']:>8.2f} "
            f"{r['t_newey_west']:>7.2f} {r['t_vs_placebo']:>8.2f} "
            f"{r['sharpe']:>8.2f}"
        )

    print()
    print("  " + "-" * 86)
    print("  OKUNUS:")
    print("    ortus  : gozlemlerin kac kat ortustugu (ufuk / dengeleme araligi)")
    print("    t(naif): ortusmeyi YOK SAYAN t — ortus>1 ise SISIRILMISTIR")
    print("    t(NW)  : Newey-West duzeltmeli t — bakilacak olan budur")
    print("    t(pls) : plaseboya karsi, ortusme duzeltmeli (asil olcut)")
    print("    Sharpe         : bu anomalinin tek basina yillik Sharpe'i")
    print()
    print("    Dort anomali test edildigi icin Bonferroni duzeltmesi gerekir:")
    print("    tek bir anomalinin anlamli sayilmasi icin p < 0.05/4 = 0.0125,")
    print("    yani kabaca t > 2.5 (plaseboya karsi).")

    _report_correlation(results)
    return 0


def _report_correlation(results: list[dict]) -> None:
    """Anomaliler BIRBIRINDEN bagimsiz mi?

    Bu, tum arastirmanin asil sorusudur: `target_seeker` gosterdi ki
    korelasyon %10'un ustundeyse kac sinyal eklenirse eklensin aylik
    10x ULASILAMAZ. Yani sinyallerin SAYISI degil BAGIMSIZLIGI onemli.
    """
    usable = [r for r in results if r.get("n_periods", 0) > 5]
    if len(usable) < 2:
        return

    print()
    print("=" * 96)
    print("BAGIMSIZLIK — anomaliler birbiriyle korele mi?")
    print("=" * 96)
    print()
    print("  Hedefe giden yol sinyal SAYISI degil BAGIMSIZLIGI (bkz. target_seeker).")
    print("  Korelasyon %10 ustundeyse portfoy Sharpe'inin tavani var.")
    print()

    names = [r["name"] for r in usable]
    print(f"  {'':<22}" + "".join(f"{n[:10]:>12}" for n in names))
    correlations = []
    for i, a in enumerate(usable):
        cells = []
        for j, b in enumerate(usable):
            n = min(len(a["series"]), len(b["series"]))
            if n < 5:
                cells.append(f"{'--':>12}")
                continue
            rho = float(np.corrcoef(a["series"][:n], b["series"][:n])[0, 1])
            cells.append(f"{rho:>12.2f}")
            if i < j:
                correlations.append(abs(rho))
        print(f"  {a['name']:<22}" + "".join(cells))

    if correlations:
        mean_rho = float(np.mean(correlations))
        print()
        print(f"  Ortalama mutlak korelasyon: {mean_rho:.3f}")
        from src.analysis.target_seeker import portfolio_sharpe

        best = max((r["sharpe"] for r in usable), default=0.0)
        if best > 0:
            ceiling = best / np.sqrt(mean_rho) if mean_rho > 0 else float("inf")
            print(f"  En iyi tek anomali Sharpe : {best:.2f}")
            print(f"  Bu korelasyonla TAVAN     : {ceiling:.2f}")
            for k in (4, 10, 20):
                print(f"    {k:>2} sinyalle: {portfolio_sharpe(best, k, mean_rho):.2f}")
    print("=" * 96)


if __name__ == "__main__":
    raise SystemExit(main())
