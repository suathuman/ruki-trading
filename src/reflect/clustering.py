"""Oruntu cikarma (Bolum 17.5).

  "Aylik olarak kazanan ve kaybeden islemler ozellik uzayinda kumelenir.
   Cikti HIPOTEZ formatinda:

     'Kayiplarin %68'i su kesisimde: seans son saati + ADX<20 + hacim
      ortalamanin altinda. Ornek: 41 islem.'"

Yontem: kara kutu kumeleme degil, YORUMLANABILIR kural madenciligi. Tek
ve iki ozellikli esik kombinasyonlari taranir, kayip yogunlugu yuksek
olanlar raporlanir. Kara kutu bir kumeleme "neden kaybettik" sorusunu
cevaplamaz; cevaplanabilir olmasi bu modulun tek amaci.

KRITIK (Bolum 17.6): buradan cikan hicbir oruntu OTOMATIK UYGULANMAZ.
Hepsi hipotez olarak kaydedilir ve Bolum 16'nin dogrulama hattina girer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class Pattern:
    """Kayiplarin yogunlastigi bir ozellik kesisimi."""

    conditions: list[str]
    n_matching: int
    n_losers_matching: int
    n_total: int
    n_losers_total: int
    total_pnl: float

    @property
    def loss_rate(self) -> float:
        return self.n_losers_matching / self.n_matching if self.n_matching else 0.0

    @property
    def baseline_loss_rate(self) -> float:
        return self.n_losers_total / self.n_total if self.n_total else 0.0

    @property
    def lift(self) -> float:
        """Taban orana gore kac kat daha kotu."""
        base = self.baseline_loss_rate
        return self.loss_rate / base if base > 0 else 0.0

    @property
    def share_of_losses(self) -> float:
        return self.n_losers_matching / self.n_losers_total if self.n_losers_total else 0.0

    def as_hypothesis(self) -> dict:
        return {
            "isim": " + ".join(self.conditions),
            "iddia": (
                f"Kayiplarin %{self.share_of_losses * 100:.0f}'i su kesisimde: "
                f"{' + '.join(self.conditions)}. Ornek: {self.n_matching} islem."
            ),
            "kaynak_turu": "reflect_clustering",
            "ornek_sayisi": self.n_matching,
            "kayip_orani": round(self.loss_rate, 3),
            "taban_kayip_orani": round(self.baseline_loss_rate, 3),
            "lift": round(self.lift, 3),
            "toplam_pnl_usd": round(self.total_pnl, 2),
            "durum": "proposed",
            "not": "OTOMATIK UYGULANMAZ — Bolum 16 dogrulama hattina girer (Bolum 17.6)",
        }

    def render(self) -> str:
        return (
            f"  Kayiplarin %{self.share_of_losses * 100:.0f}'i: {' + '.join(self.conditions)}\n"
            f"    ornek {self.n_matching} islem, kayip orani %{self.loss_rate * 100:.0f} "
            f"(taban %{self.baseline_loss_rate * 100:.0f}, lift {self.lift:.2f}x), "
            f"toplam PnL {self.total_pnl:+.2f} $"
        )


@dataclass
class ClusterReport:
    patterns: list[Pattern] = field(default_factory=list)
    n_trades: int = 0
    min_sample: int = 30

    @property
    def actionable(self) -> list[Pattern]:
        """Bolum 17.6: parametre degisikligi icin en az 30 benzer vaka."""
        return [p for p in self.patterns if p.n_matching >= self.min_sample]

    def hypotheses(self) -> list[dict]:
        return [p.as_hypothesis() for p in self.actionable]

    def render(self) -> str:
        if not self.patterns:
            return f"ORUNTU ANALIZI: {self.n_trades} islemde anlamli oruntu bulunamadi"
        lines = [f"ORUNTU ANALIZI (Bolum 17.5) — {self.n_trades} islem", "─" * 70]
        for p in self.patterns:
            lines.append(p.render())
            if p.n_matching < self.min_sample:
                lines.append(
                    f"    [ornek {p.n_matching} < {self.min_sample}: AKSIYON YOK, izlemede]"
                )
        lines.append("─" * 70)
        lines.append(
            f"  {len(self.actionable)} oruntu minimum ornegi gecti -> hipotez olarak kaydedildi"
        )
        return "\n".join(lines)


def _conditions_for(frame: pd.DataFrame, column: str) -> list[tuple[str, pd.Series]]:
    """Bir ozellik icin yorumlanabilir esik kosullari uretir.

    Esikler ceyrekliklerden turetilir. Keyfi sabitler yerine verinin
    kendi dagilimini kullanmak, olcekleri birbirinden cok farkli
    ozelliklerde (ADX vs hacim orani vs fiyat) tek dogru yaklasimdir.
    """
    series = pd.to_numeric(frame[column], errors="coerce")
    valid = series.dropna()
    if len(valid) < 10 or valid.nunique() < 3:
        return []
    q25, q75 = valid.quantile(0.25), valid.quantile(0.75)
    out: list[tuple[str, pd.Series]] = []
    if q25 > valid.min():
        out.append((f"{column} < {q25:.3g}", series < q25))
    if q75 < valid.max():
        out.append((f"{column} > {q75:.3g}", series > q75))
    return out


def find_patterns(
    frame: pd.DataFrame,
    pnl_column: str = "pnl_usd",
    feature_columns: list[str] | None = None,
    min_sample: int = 10,
    min_lift: float = 1.3,
    max_patterns: int = 8,
    max_depth: int = 2,
) -> ClusterReport:
    """Kayip yogunlugunu artiran ozellik kesisimlerini bulur.

    Args:
        frame: islem basina bir satir; ozellik sutunlari + pnl.
        min_lift: taban kayip oranina gore minimum kotulesme carpani.
        max_depth: en fazla kac ozellik kesistirilsin (2 = okunabilir kalir).
    """
    if frame.empty or pnl_column not in frame.columns:
        return ClusterReport(n_trades=0, min_sample=min_sample)

    n_total = len(frame)
    losers = frame[pnl_column] < 0
    n_losers = int(losers.sum())
    if n_losers == 0:
        return ClusterReport(n_trades=n_total, min_sample=min_sample)

    if feature_columns is None:
        feature_columns = [
            c
            for c in frame.columns
            if c != pnl_column and pd.api.types.is_numeric_dtype(frame[c])
        ]

    candidates: list[tuple[str, pd.Series]] = []
    for col in feature_columns:
        candidates.extend(_conditions_for(frame, col))

    found: list[Pattern] = []
    for depth in range(1, max_depth + 1):
        for combo in combinations(candidates, depth):
            # Ayni sutunun iki kosulunu kesistirmek anlamsiz.
            cols = [label.split(" ")[0] for label, _ in combo]
            if len(set(cols)) != len(cols):
                continue
            mask = np.logical_and.reduce([m.fillna(False).to_numpy() for _, m in combo])
            n_match = int(mask.sum())
            if n_match < min_sample or n_match == n_total:
                continue
            n_loss_match = int((losers.to_numpy() & mask).sum())
            pattern = Pattern(
                conditions=[label for label, _ in combo],
                n_matching=n_match,
                n_losers_matching=n_loss_match,
                n_total=n_total,
                n_losers_total=n_losers,
                total_pnl=float(frame.loc[mask, pnl_column].sum()),
            )
            if pattern.lift >= min_lift:
                found.append(pattern)

    # En cok kaybi aciklayan ve en yuksek lift'e sahip oruntuler once.
    found.sort(key=lambda p: (p.share_of_losses * p.lift), reverse=True)

    # Alt kume oruntuleri ele: "ADX<20" ve "ADX<20 + hacim<1" ayni seyi
    # iki kere soylemesin, okunabilirlik bozulmasin.
    deduped: list[Pattern] = []
    for p in found:
        if any(set(d.conditions).issubset(set(p.conditions)) for d in deduped):
            continue
        deduped.append(p)
        if len(deduped) >= max_patterns:
            break

    return ClusterReport(patterns=deduped, n_trades=n_total, min_sample=min_sample)


def compare_winners_losers(
    frame: pd.DataFrame, pnl_column: str = "pnl_usd", feature_columns: list[str] | None = None
) -> pd.DataFrame:
    """Kazanan ve kaybeden islemlerin ozellik ortalamalarini karsilastirir.

    Oruntu madenciligini tamamlar: kesisim bulunamasa bile hangi
    ozelliklerin sistematik olarak ayristigini gosterir.
    """
    if frame.empty or pnl_column not in frame.columns:
        return pd.DataFrame()

    if feature_columns is None:
        feature_columns = [
            c
            for c in frame.columns
            if c != pnl_column and pd.api.types.is_numeric_dtype(frame[c])
        ]

    winners = frame[frame[pnl_column] > 0]
    losers = frame[frame[pnl_column] < 0]
    if winners.empty or losers.empty:
        return pd.DataFrame()

    rows = []
    for col in feature_columns:
        w, losing = winners[col].dropna(), losers[col].dropna()
        if len(w) < 3 or len(losing) < 3:
            continue
        pooled_sd = np.sqrt((w.var(ddof=1) + losing.var(ddof=1)) / 2)
        rows.append(
            {
                "feature": col,
                "winners_mean": round(float(w.mean()), 4),
                "losers_mean": round(float(losing.mean()), 4),
                # Cohen's d: fark, olcekten bagimsiz buyukluk olarak.
                "effect_size": round(float((w.mean() - losing.mean()) / pooled_sd), 3)
                if pooled_sd > 0
                else 0.0,
            }
        )
    out = pd.DataFrame(rows)
    return out.reindex(out["effect_size"].abs().sort_values(ascending=False).index) if not out.empty else out
