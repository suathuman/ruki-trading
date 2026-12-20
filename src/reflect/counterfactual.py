"""Karsi-olgusal analiz (Bolum 17.7).

  "Kapanmis tum islemler uzerinde toplu simulasyon — EK VERI GEREKTIRMEZ,
   en somut iyilestirmeler buradan gelir."

Sorulan sorular:
  - Stop 0.5 ATR daha genis olsaydi?
  - Hedef 1 ATR daha uzak olsaydi?
  - Pozisyon 2 saat daha tutulsaydi?
  - Sadece trend rejiminde islem yapilsaydi?
  - Seansin ilk saatinde hic islem yapilmasaydi?

KRITIK SINIR (Bolum 17.6): buradan cikan hicbir sonuc DOGRUDAN
uygulanmaz. Karsi-olgusal analiz HIPOTEZ uretir; hipotez ayni
dogrulama hattina (backtest -> istatistiksel esik -> shadow mode)
girer. Aksi halde bu modul, gecmise en iyi uyan parametreyi bulan bir
overfit makinesine donusur.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from src.backtest.metrics import TradeRecord, profit_factor


@dataclass(frozen=True)
class CounterfactualPath:
    """Bir islemin, kapanistan sonra olculebilen yol bilgisi.

    Bu veri islem KAPANDIKTAN sonra fiyat serisinden uretilir; canli
    kararda kullanilamaz (kullanilirsa look-ahead olur).
    """

    trade: TradeRecord
    mae_price: float   # maksimum aleyhte fiyat (worst excursion)
    mfe_price: float   # maksimum lehte fiyat (best excursion)
    atr_at_entry: float
    price_after_extra_bars: float | None = None


@dataclass(frozen=True)
class CounterfactualResult:
    name: str
    question: str
    baseline_pnl: float
    hypothetical_pnl: float
    baseline_profit_factor: float
    hypothetical_profit_factor: float
    trades_affected: int
    sample_size: int

    @property
    def improvement_usd(self) -> float:
        return self.hypothetical_pnl - self.baseline_pnl

    @property
    def is_meaningful(self) -> bool:
        """Bolum 17.6 minimum ornek kurali + tutarlilik sarti.

        Iki kosul birlikte aranir:
          1. En az 30 benzer vaka (Bolum 17.6).
          2. Hem PnL hem PROFIT FACTOR iyilesmeli.

        Ikinci sart sart: PnL'i artiran ama profit factor'u DUSUREN bir
        senaryo, birkac buyuk kazancla cok sayida kucuk kaybi ortmektir.
        Bolum 15.5 metrik onceligi zaten "maks DD -> profit factor ->
        getiri" diyor; getiriyi tek basina okumak o siralamayi ters
        cevirir. Bir stratejiyi kapatmanin PnL'i artirmasi da bu tuzagin
        klasik ornegidir: kalan islemler daha az ama daha riskli olabilir.
        """
        if self.sample_size < 30:
            return False
        if self.improvement_usd <= 1e-6:
            return False
        return self.hypothetical_profit_factor > self.baseline_profit_factor

    def as_hypothesis(self) -> dict | None:
        """Anlamliysa dogrulama hattina girecek hipoteze cevirir."""
        if not self.is_meaningful or self.improvement_usd <= 0:
            return None
        return {
            "isim": self.name,
            "iddia": self.question,
            "kaynak_turu": "reflect_counterfactual",
            "ornek_sayisi": self.sample_size,
            "gozlenen_iyilesme_usd": round(self.improvement_usd, 2),
            "gozlenen_profit_factor": round(self.hypothetical_profit_factor, 3),
            "durum": "proposed",
            "not": "DOGRUDAN UYGULANMAZ — Bolum 16 dogrulama hattina girer",
        }

    def render(self) -> str:
        arrow = "+" if self.improvement_usd >= 0 else ""
        if self.is_meaningful:
            flag = ""
        elif self.sample_size < 30:
            flag = "  [ornek yetersiz]"
        elif self.improvement_usd <= 1e-6:
            flag = "  [iyilesme yok]"
        else:
            flag = "  [PnL artiyor ama PF dusuyor — aday DEGIL]"
        return (
            f"  {self.question:<52s} {arrow}{self.improvement_usd:7.2f} $  "
            f"PF {self.baseline_profit_factor:.2f} -> {self.hypothetical_profit_factor:.2f}"
            f"  (n={self.sample_size}){flag}"
        )


def _pf_and_pnl(pnls: list[float]) -> tuple[float, float]:
    fake = [
        TradeRecord("", "", "", "long", p, 1, 1, 1, 1, 0, 0, "") for p in pnls
    ]
    return profit_factor(fake), float(sum(pnls))


def wider_stop(paths: list[CounterfactualPath], extra_atr: float = 0.5) -> CounterfactualResult:
    """Stop `extra_atr` kadar genis olsaydi ne olurdu?

    Mantik: stopu genisletmek, MAE'si eski stopu gecen ama yeni stopu
    gecmeyen islemleri kurtarir. Kurtarilan islem, hedefe ulasabilirse
    hedef PnL'ini alir; ulasamazsa cikis fiyatinda kapanir.
    """
    base, hypo = [], []
    affected = 0
    for p in paths:
        t = p.trade
        base.append(t.pnl_usd)
        if p.atr_at_entry <= 0 or t.exit_reason != "stop":
            hypo.append(t.pnl_usd)
            continue
        sign = 1 if t.direction == "long" else -1
        widened_stop = t.exit_price - sign * extra_atr * p.atr_at_entry
        survived = (p.mae_price > widened_stop) if sign > 0 else (p.mae_price < widened_stop)
        if not survived:
            # Yine stoplanirdi, ama daha genis stopla -> daha buyuk kayip.
            loss = (widened_stop - t.entry_price) * sign * t.size - t.cost_usd
            hypo.append(loss)
            affected += 1
            continue
        # Kurtarildi: MFE hedefe ulastiysa hedef, yoksa MFE'de kapanis.
        exit_p = p.mfe_price
        hypo.append((exit_p - t.entry_price) * sign * t.size - t.cost_usd)
        affected += 1
    bpf, bp = _pf_and_pnl(base)
    hpf, hp = _pf_and_pnl(hypo)
    return CounterfactualResult(
        f"stop_{extra_atr}atr_genis", f"Stop {extra_atr} ATR daha genis olsaydi?",
        bp, hp, bpf, hpf, affected, len(paths),
    )


def farther_target(paths: list[CounterfactualPath], extra_atr: float = 1.0) -> CounterfactualResult:
    """Hedef `extra_atr` kadar uzak olsaydi?"""
    base, hypo = [], []
    affected = 0
    for p in paths:
        t = p.trade
        base.append(t.pnl_usd)
        if p.atr_at_entry <= 0 or t.exit_reason != "target":
            hypo.append(t.pnl_usd)
            continue
        sign = 1 if t.direction == "long" else -1
        farther = t.exit_price + sign * extra_atr * p.atr_at_entry
        reached = (p.mfe_price >= farther) if sign > 0 else (p.mfe_price <= farther)
        affected += 1
        if reached:
            hypo.append((farther - t.entry_price) * sign * t.size - t.cost_usd)
        else:
            # Hedefe ulasamaz, stopa donebilir; muhafazakar: giriste kapanir.
            hypo.append(-t.cost_usd)
    bpf, bp = _pf_and_pnl(base)
    hpf, hp = _pf_and_pnl(hypo)
    return CounterfactualResult(
        f"hedef_{extra_atr}atr_uzak", f"Hedef {extra_atr} ATR daha uzak olsaydi?",
        bp, hp, bpf, hpf, affected, len(paths),
    )


def regime_filter(paths: list[CounterfactualPath], allowed: set[str]) -> CounterfactualResult:
    """Sadece belirli rejimlerde islem yapilsaydi?"""
    base = [p.trade.pnl_usd for p in paths]
    kept = [p.trade.pnl_usd for p in paths if p.trade.regime in allowed]
    bpf, bp = _pf_and_pnl(base)
    hpf, hp = _pf_and_pnl(kept)
    return CounterfactualResult(
        f"sadece_{'_'.join(sorted(allowed))}",
        f"Sadece {', '.join(sorted(allowed))} rejiminde islem yapilsaydi?",
        bp, hp, bpf, hpf, len(base) - len(kept), len(paths),
    )


def strategy_filter(paths: list[CounterfactualPath], strategy: str) -> CounterfactualResult:
    base = [p.trade.pnl_usd for p in paths]
    kept = [p.trade.pnl_usd for p in paths if p.trade.strategy != strategy]
    bpf, bp = _pf_and_pnl(base)
    hpf, hp = _pf_and_pnl(kept)
    return CounterfactualResult(
        f"{strategy}_kapali", f"{strategy} kapali olsaydi?",
        bp, hp, bpf, hpf, len(base) - len(kept), len(paths),
    )


def hour_filter(paths: list[CounterfactualPath], excluded_hours: set[int]) -> CounterfactualResult:
    base, kept = [], []
    for p in paths:
        base.append(p.trade.pnl_usd)
        hour = p.trade.opened_at.hour if p.trade.opened_at else None
        if hour is None or hour not in excluded_hours:
            kept.append(p.trade.pnl_usd)
    bpf, bp = _pf_and_pnl(base)
    hpf, hp = _pf_and_pnl(kept)
    return CounterfactualResult(
        "saat_filtresi",
        f"{sorted(excluded_hours)} UTC saatlerinde islem yapilmasaydi?",
        bp, hp, bpf, hpf, len(base) - len(kept), len(paths),
    )


@dataclass
class CounterfactualReport:
    results: list[CounterfactualResult] = field(default_factory=list)

    @property
    def meaningful(self) -> list[CounterfactualResult]:
        return [r for r in self.results if r.is_meaningful and r.improvement_usd > 0]

    def hypotheses(self) -> list[dict]:
        return [h for r in self.meaningful if (h := r.as_hypothesis())]

    def render(self) -> str:
        lines = ["KARSI-OLGUSAL ANALIZ (Bolum 17.7)", "─" * 92]
        lines += [r.render() for r in self.results]
        lines.append("─" * 92)
        if self.meaningful:
            lines.append(
                f"  {len(self.meaningful)} anlamli iyilesme adayi -> HIPOTEZ olarak "
                "kaydedildi (dogrudan UYGULANMAZ, Bolum 16 hattina girer)"
            )
        else:
            lines.append("  anlamli iyilesme adayi yok — mevcut parametreler korunuyor")
        return "\n".join(lines)


def run_all(paths: list[CounterfactualPath], strategies: list[str] | None = None) -> CounterfactualReport:
    """Bolum 17.7'deki tum karsi-olgusal sorulari kosar."""
    if not paths:
        return CounterfactualReport()
    report = CounterfactualReport()
    report.results.append(wider_stop(paths, 0.5))
    report.results.append(wider_stop(paths, 1.0))
    report.results.append(farther_target(paths, 1.0))
    report.results.append(regime_filter(paths, {"trend"}))
    report.results.append(regime_filter(paths, {"trend", "range"}))
    for strat in strategies or sorted({p.trade.strategy for p in paths}):
        report.results.append(strategy_filter(paths, strat))
    report.results.append(hour_filter(paths, {14, 15}))  # seansin ilk saati (UTC)
    return report
