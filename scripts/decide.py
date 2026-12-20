#!/usr/bin/env python
"""KARAR RAPORU — "ne yapmak mantikli, oranlar ne?"

Bu betik bir tavsiye vermez; olculen rakamlarla dort secenegi yan yana
koyar ve hangisinin YANILMAYA DAYANIKLI oldugunu gosterir.

UC SORU CEVAPLANIR:
  1. 10x ve 15x'in bir aylik olasiligi nedir?
  2. 12 ay sonunda her risk seviyesi nereye goturur?
  3. Ya olctugumuz edge GERCEK DEGILSE?

UCUNCU SORU BELIRLEYICIDIR:
  earnings_drift plaseboyu t=+2.13 ile geciyor ama Bonferroni'yi
  GECMIYOR (p=0.033 -> duzeltilmis 0.82). Yani edge'in gercek oldugu
  ISPATLANMIS DEGIL. Dogru karar, edge gercekse iyi sonuc veren degil,
  edge SAHTE CIKARSA da bizi ayakta tutan karardir.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

MEASURED_WIN_RATE = 0.53
MEASURED_REWARD_RISK = 1.06
COST_PCT = 0.0024
TRADES_PER_MONTH = 34
RUIN_THRESHOLD = 0.30


def simulate(
    win_rate: float, reward_risk: float, fraction: float, months: int,
    trades_per_month: int = TRADES_PER_MONTH, paths: int = 40_000,
    cost: float = COST_PCT, seed: int = 3,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Returns: (son ozkaynak, iflas maskesi, 10x'e degdi mi)."""
    rng = np.random.default_rng(seed)
    equity = np.ones(paths)
    ruined = np.zeros(paths, dtype=bool)
    touched = np.zeros(paths, dtype=bool)
    net_r = reward_risk - cost / max(win_rate, 1e-9)

    for _ in range(months * trades_per_month):
        wins = rng.random(paths) < win_rate
        delta = np.where(wins, fraction * net_r, -fraction)
        equity = np.where(ruined, equity, equity * (1 + delta))
        ruined |= equity <= RUIN_THRESHOLD
        touched |= equity >= 10.0
    return equity, ruined, touched


def main() -> int:
    parser = argparse.ArgumentParser(description="Karar raporu")
    parser.add_argument("--equity", type=float, default=2000.0)
    parser.add_argument("--months", type=int, default=12)
    args = parser.parse_args()

    from src.analysis.instrument_survey import growth_ceiling
    from src.analysis.target_seeker import minimum_risk_for_target, sharpe_for_target

    kelly = growth_ceiling(MEASURED_WIN_RATE, MEASURED_REWARD_RISK, TRADES_PER_MONTH)[
        "kelly_fraction"
    ]
    levels = [
        ("Hedef kovalama", 0.30),
        ("Agresif", 0.15),
        ("Tam Kelly", kelly),
        ("Yarim Kelly", kelly / 2),
    ]

    print("=" * 88)
    print(f"KARAR RAPORU — {args.equity:,.0f} $ ile baslangic")
    print("=" * 88)
    print()
    print(f"  Olculen edge: kazanma %{MEASURED_WIN_RATE * 100:.0f}, "
          f"R={MEASURED_REWARD_RISK:.2f}, maliyet %{COST_PCT * 100:.2f}")
    print(f"  Kelly orani : %{kelly * 100:.1f}")
    print()

    # --- 1. Bir aylik olasiliklar ---
    print("-" * 88)
    print("  1. BIR AYDA hedefe ulasma olasiligi (en iyi risk seviyesinde)")
    print()
    for target in (10.0, 15.0):
        r = minimum_risk_for_target(
            target, MEASURED_WIN_RATE, MEASURED_REWARD_RISK, TRADES_PER_MONTH,
            paths=25_000,
        )
        print(f"     {target:>5.0f}x : ulasma %{r.hit_probability * 100:>5.2f}   "
              f"iflas %{r.ruin_probability * 100:>4.1f}   "
              f"gereken risk %{r.best_fraction * 100:.0f}")
    print()

    # --- 2. 12 ay sonunda ---
    print("-" * 88)
    print(f"  2. {args.months} AY SONUNDA (edge gercekse)")
    print()
    print(f"     {'strateji':<20} {'medyan':>10} {'%25':>9} {'%75':>10} "
          f"{'iflas':>8} {'10x gordu':>10}")
    print("     " + "-" * 70)
    for label, f in levels:
        equity, ruined, touched = simulate(
            MEASURED_WIN_RATE, MEASURED_REWARD_RISK, f, args.months
        )
        print(f"     {label:<20} {np.median(equity) * args.equity:>9,.0f}$ "
              f"{np.percentile(equity, 25) * args.equity:>8,.0f}$ "
              f"{np.percentile(equity, 75) * args.equity:>9,.0f}$ "
              f"{ruined.mean():>7.1%} {touched.mean():>9.2%}")
    print()
    print("     '10x gordu' = herhangi bir ANDA 10x'e degdi mi. Degmek")
    print("     yetmez, o an cikmak gerekir — sistem otomatik, cikmaz.")
    print()

    # --- 3. Ya edge sahteyse? ---
    print("-" * 88)
    print("  3. YA EDGE GERCEK DEGILSE (Bonferroni'yi gecmedi)")
    print()
    print(f"     {'strateji':<20} {'edge GERCEKSE':>18} {'edge SIFIRSA':>18} {'dayanikli mi':>14}")
    print("     " + "-" * 72)
    for label, f in levels:
        real, _, _ = simulate(MEASURED_WIN_RATE, MEASURED_REWARD_RISK, f, args.months)
        fake, _, _ = simulate(0.50, 1.00, f, args.months)
        median_real = float(np.median(real)) * args.equity
        median_fake = float(np.median(fake)) * args.equity
        robust = "EVET" if median_fake >= args.equity * 0.5 else "hayir"
        print(f"     {label:<20} {median_real:>16,.0f}$ {median_fake:>16,.0f}$ {robust:>14}")
    print()
    print("     Dikkat: %30 riskte edge'in GERCEK olmasi bile sonucu")
    print("     kurtarmiyor (520 $ / 515 $). O risk seviyesinde hesabi")
    print("     bitiren sey edge'in yoklugu degil, asiri bahis.")
    print()

    need = sharpe_for_target(10.0).required_sharpe
    print("=" * 88)
    print(f"  Aylik 10x icin gereken Sharpe {need:.2f}; olculen en iyi tek sinyal 0.43,")
    print("  alti sinyalin korelasyon tavani 0.99. Fark parametreyle kapanmaz.")
    print("=" * 88)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
