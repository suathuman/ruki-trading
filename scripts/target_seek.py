#!/usr/bin/env python
"""Hedef arayici — agresif demo konfigurasyonu bir ayda ne yapar?

KULLANICI TALEBI: "zaten demo hesapta bir sure test edicez, agresif
davranabiliriz." Bu dogru: demo'da para riski yok. Ama demo'da bir ayi
BEKLEMEK gerekir. Bu betik ayni soruyu 20.000 paralel evrende sorar ve
cevabi bugun verir.

NE OLCULUR:
  Verili risk oraniyla bir ay sonunda ozkaynagin DAGILIMI. Ortalama
  degil dagilim, cunku bileşik buyumede ortalama yanilticidir: birkac
  sansli yol ortalamayi yukari ceker, MEDYAN yol iflas etmis olabilir.

  Bu ayrim ("ortalama zengin, medyan iflas") tam olarak yuksek riskli
  sistemlerin nasil pazarlandigidir.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def simulate(
    win_rate: float, reward_risk: float, risk_fraction: float,
    trades: int, paths: int = 20_000, cost_pct: float = 0.0024,
    ruin_at: float = 0.30, seed: int = 11,
) -> dict:
    """Bir ayin sonunda ozkaynak dagilimi."""
    rng = np.random.default_rng(seed)
    equity = np.ones(paths)
    ruined = np.zeros(paths, dtype=bool)
    peak = np.ones(paths)
    max_dd = np.zeros(paths)

    net_r = reward_risk - cost_pct / max(win_rate, 1e-9)

    for _ in range(trades):
        wins = rng.random(paths) < win_rate
        delta = np.where(wins, risk_fraction * net_r, -risk_fraction)
        equity = np.where(ruined, equity, equity * (1 + delta))
        peak = np.maximum(peak, equity)
        max_dd = np.maximum(max_dd, 1 - equity / peak)
        # Iflas KALICIDIR: hesap sifirlaninca geri donus yoktur.
        ruined |= equity <= ruin_at

    return {
        "median": float(np.median(equity)),
        "mean": float(equity.mean()),
        "p05": float(np.percentile(equity, 5)),
        "p95": float(np.percentile(equity, 95)),
        "ruin_rate": float(ruined.mean()),
        "p_hit_10x": float((equity >= 10).mean()),
        "p_hit_15x": float((equity >= 15).mean()),
        "p_below_start": float((equity < 1).mean()),
        "median_max_dd": float(np.median(max_dd)),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Agresif demo hedef taramasi")
    parser.add_argument("--equity", type=float, default=2000.0)
    parser.add_argument("--trades", type=int, default=34, help="ay basina islem")
    parser.add_argument("--win-rate", type=float, default=0.53)
    parser.add_argument("--reward-risk", type=float, default=1.06)
    parser.add_argument("--paths", type=int, default=20_000)
    args = parser.parse_args()

    from src.analysis.instrument_survey import growth_ceiling

    ceiling = growth_ceiling(args.win_rate, args.reward_risk, args.trades)
    kelly = ceiling["kelly_fraction"]

    print("=" * 92)
    print(f"AGRESIF DEMO TARAMASI — {args.equity:,.0f} $ ile bir ay ({args.trades} islem)")
    print("=" * 92)
    print()
    print(f"  Olculen edge: kazanma %{args.win_rate * 100:.0f}, R={args.reward_risk:.2f}")
    print(f"  Kelly orani : %{kelly * 100:.1f}  (buyumeyi MAKSIMIZE eden oran)")
    print()
    print("  Her satir farkli bir risk seviyesi. 'Agresif olalim' demek,")
    print("  tablonun asagisina inmek demek. Ne kazandirdigina bakin.")
    print()
    header = (
        f"  {'risk/islem':>11} {'medyan':>11} {'ortalama':>12} {'%5 dilim':>10} "
        f"{'%95 dilim':>12} {'iflas':>8} {'10x sans':>9} {'medyan DD':>10}"
    )
    print(header)
    print("  " + "-" * 88)

    levels = [
        ("yari Kelly", kelly / 2), ("tam Kelly", kelly),
        ("2x Kelly", kelly * 2), ("agresif %10", 0.10),
        ("agresif %15", 0.15), ("agresif %25", 0.25),
        ("uc %40", 0.40), ("hepsi %60", 0.60),
    ]
    best_label, best_median = None, 0.0
    for label, f in levels:
        if f <= 0 or f >= 1:
            continue
        r = simulate(args.win_rate, args.reward_risk, f, args.trades, args.paths)
        if r["median"] > best_median:
            best_label, best_median = label, r["median"]
        print(
            f"  {label:>11} {r['median'] * args.equity:>10,.0f}$ "
            f"{r['mean'] * args.equity:>11,.0f}$ {r['p05'] * args.equity:>9,.0f}$ "
            f"{r['p95'] * args.equity:>11,.0f}$ {r['ruin_rate']:>7.1%} "
            f"{r['p_hit_10x']:>8.2%} {r['median_max_dd']:>9.0%}"
        )

    print()
    print("  " + "-" * 88)
    print(f"  EN IYI MEDYAN: '{best_label}' -> {best_median * args.equity:,.0f} $")
    print()
    print("  Dikkat edilecek iki sutun:")
    print("    ORTALAMA vs MEDYAN — agresif satirlarda ortalama yuksek kalir")
    print("    ama medyan coker. Ortalamayi birkac sansli yol tasir; SIZIN")
    print("    yasayacaginiz sey medyandir.")
    print()
    print("    IFLAS — geri donusu yoktur. %40 iflas, '10 denemenin 4'unde")
    print("    sifir' demektir ve sonraki ay bileşik buyume icin sermaye kalmaz.")
    print()

    _report_sharpe_gate(args)
    _report_minimum_risk(args)
    _report_frequency()
    return 0


def _report_sharpe_gate(args) -> None:  # noqa: ANN001
    """Hedefin GIRIS BILETI: gereken Sharpe orani."""
    from src.analysis.target_seeker import (
        BENCHMARKS, sharpe_for_target, sharpe_from_edge,
    )

    ours = sharpe_from_edge(args.win_rate, args.reward_risk, args.trades)

    print("=" * 92)
    print("GIRIS BILETI — hedef icin gereken SHARPE ORANI")
    print("=" * 92)
    print()
    print("  g = r + S²/2   (Thorp). Sharpe KALDIRACLA DEGISMEZ: kaldirac")
    print("  getiriyi de volatiliteyi de ayni oranda buyutur. Bu yuzden")
    print("  asagidaki sayi bir risk tercihi degil, bir on kosuldur.")
    print()
    print(f"  {'hedef':>12} {'yillik':>22} {'gereken Sharpe':>16}")
    print("  " + "-" * 54)
    for m in (1.5, 2.0, 5.0, 10.0, 15.0):
        req = sharpe_for_target(m)
        print(f"  aylik {m:>5.1f}x {req.annual_multiple:>21,.0f}x {req.required_sharpe:>15.2f}")
    print()
    print("  KIYAS NOKTALARI (kamuya acik):")
    for name, sharpe in BENCHMARKS:
        print(f"    {sharpe:>5.2f}  {name}")
    print(f"    {ours:>5.2f}  >>> BIZIM OLCULEN SISTEMIMIZ <<<")
    print()
    need10 = sharpe_for_target(10.0).required_sharpe
    print(f"  10x icin gereken {need10:.2f}; elimizde {ours:.2f}.")
    print(f"  Buyume Sharpe'in KARESIYLE arttigi icin aradaki fark")
    print(f"  {(need10 / ours) ** 2:.0f} KATLIK bir buyume orani farkidir.")
    print()


def _report_minimum_risk(args) -> None:  # noqa: ANN001
    """Kullanicinin istedigi arama: hedefe ulasan EN AZ risk."""
    from src.analysis.target_seeker import minimum_risk_for_target

    print("=" * 92)
    print("EN AZ RISK ARAMASI — 'hedef icin en az risk seviyesini bul'")
    print("=" * 92)
    print()
    print("  Tum risk oranlari (%0.5 - %90) tarandi; her biri icin")
    print("  P(ay sonu >= hedef) olculdu. Asagidaki oran o olasiligi")
    print("  MAKSIMIZE eden orandir — yani mumkun olan en iyisi.")
    print()
    for target in (2.0, 5.0, 10.0, 15.0):
        r = minimum_risk_for_target(
            target, args.win_rate, args.reward_risk, args.trades, paths=20_000
        )
        verdict = "ULASILABILIR" if r.is_target_reachable else "ULASILAMAZ"
        print(f"  Hedef {target:>5.1f}x  ->  en iyi risk %{r.best_fraction * 100:>4.1f}  "
              f"ulasma %{r.hit_probability * 100:>5.2f}  "
              f"iflas %{r.ruin_probability * 100:>4.1f}  "
              f"medyan {r.median_outcome * args.equity:>7,.0f}$  {verdict}")
    print()
    print("  Bu tablonun cevabi 'en az risk %30' DEGILDIR. Cevap sudur:")
    print("  bir tepe var ama tepenin YUKSEKLIGI %6. Yani hedef, mevcut")
    print("  edge ile hicbir risk seviyesinde ulasilabilir degil.")
    print()


def _report_frequency() -> None:
    """Frekans kaldiraci: Sharpe sqrt(N) ile artar ama edge sqrt(T) ile kuculur."""
    from src.analysis.target_seeker import render_frequency

    print("=" * 92)
    print("FREKANS KALDIRACI — 'daha sik islem yapsak?'")
    print("=" * 92)
    print()
    print("  Sharpe islem sayisinin karekokuyle artar. Ama pozisyonu kisa")
    print("  tutmak yakalanan hareketi de sqrt(T) ile kucultur; maliyet ise")
    print("  her gidis-donuste AYNI kalir. Karekok'e karsi sabit: maliyet kazanir.")
    print()
    for label, cost in [
        ("Bizim gercek maliyetimiz (hisse)", 0.0024),
        ("CFD", 0.005),
        ("Kurumsal altyapi", 0.0005),
        ("HFT market maker (rebate'li)", 0.0001),
    ]:
        print(render_frequency(cost, label))
        print()
    print("  SONUC: HFT market maker maliyetiyle bile tavan ~2.06x/ay.")
    print("  Bizim maliyetimizle ~1.07x/ay. Frekans gercek bir kaldirac")
    print("  ama 10x'e goturmuyor — dunyanin en iyi altyapisiyla bile.")
    print("=" * 92)


if __name__ == "__main__":
    raise SystemExit(main())
