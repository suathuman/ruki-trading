"""Ham strateji edge olcumu — portfoy kisitlarindan BAGIMSIZ.

Neden ayri bir arac gerekiyor:
  Tam backtest, strateji edge'i ile portfoy yonetimini (drawdown circiri,
  eszamanli pozisyon limiti, haftalik islem limiti) ic ice olcer. Circir
  %8 drawdown'da devreye girip yeni pozisyonlari kestiginde, geri kalan
  donemde strateji hic olculemez — sonuc "strateji kotu" gibi gorunur
  ama aslinda "strateji ERKEN olculmeyi birakti"dir.

  Bu modul o ayrimi yapar: HER sinyali alir, her birine SABIT 1R risk
  verir ve dagilimi olcer. Cikan sayi tek bir soruyu cevaplar:

      "Bu stratejinin pozitif beklenen degeri var mi?"

  Cevap hayirsa hicbir pozisyon boyutlandirmasi, hicbir kaldirac ve
  hicbir risk ayari onu kara ceviremez (Bolum 2.3: hedef pozitif beklenen
  degerdir). Cevap evetse, portfoy katmani o edge'i nasil hasat edecegi
  ayri bir sorudur.

UYARI: buradaki sayilar portfoy kisitlari OLMADAN olculur. Gercek
sistem her zaman daha dusuk getirir. Bu bir hedef degil, TAVAN olcumudur.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from src.config.schema import CostConfig, Regime
from src.core.types import Direction, MarketContext, Rationale, Signal
from src.cost.model import CostModel
from src.features.indicators import decision_frame
from src.features.regime import detect_regime, ema_aligned
from src.strategies.base import Strategy
from src.utils.timeutils import UTC


@dataclass
class TradeOutcome:
    """Tek bir sinyalin, portfoy kisiti olmadan sonucu."""

    ticker: str
    strategy: str
    regime: str
    direction: str
    entry: float
    exit: float
    stop: float
    bars_held: int
    r_multiple: float
    """Kazanc/kayip, RISK BIRIMI cinsinden. -1.0 = tam stop, +3.0 = 3R kazanc."""
    exit_reason: str
    cost_r: float
    """Maliyetin risk birimi cinsinden karsiligi."""

    @property
    def net_r(self) -> float:
        return self.r_multiple - self.cost_r

    @property
    def is_win(self) -> bool:
        return self.net_r > 0


@dataclass
class EdgeReport:
    """Bir stratejinin ham edge olcumu."""

    strategy: str
    outcomes: list[TradeOutcome] = field(default_factory=list)
    signals_generated: int = 0
    symbols_scanned: int = 0

    @property
    def n(self) -> int:
        return len(self.outcomes)

    @property
    def r_values(self) -> np.ndarray:
        return np.array([o.net_r for o in self.outcomes]) if self.outcomes else np.array([])

    @property
    def win_rate(self) -> float:
        if not self.outcomes:
            return 0.0
        return sum(1 for o in self.outcomes if o.is_win) / len(self.outcomes)

    @property
    def expectancy_r(self) -> float:
        """Islem basina beklenen R. POZITIF olmasi sart.

        Bu tek sayi, stratejinin yasayip yasamadigini soyler.
        """
        return float(self.r_values.mean()) if self.n else 0.0

    @property
    def avg_win_r(self) -> float:
        wins = self.r_values[self.r_values > 0]
        return float(wins.mean()) if len(wins) else 0.0

    @property
    def avg_loss_r(self) -> float:
        losses = self.r_values[self.r_values < 0]
        return float(-losses.mean()) if len(losses) else 0.0

    @property
    def reward_risk(self) -> float:
        return self.avg_win_r / self.avg_loss_r if self.avg_loss_r > 0 else 0.0

    @property
    def profit_factor(self) -> float:
        wins = self.r_values[self.r_values > 0].sum()
        losses = -self.r_values[self.r_values < 0].sum()
        if losses <= 0:
            return 999.0 if wins > 0 else 0.0
        return float(wins / losses)

    @property
    def best_r(self) -> float:
        return float(self.r_values.max()) if self.n else 0.0

    @property
    def tail_contribution(self) -> float:
        """En iyi %10 islemin toplam kazanca katkisi.

        Trend takibinde bu oran YUKSEK olmali (sisman kuyruk). Dusukse
        strateji kazananlari erken kesiyor demektir.
        """
        wins = self.r_values[self.r_values > 0]
        if len(wins) < 10:
            return 0.0
        cutoff = np.percentile(wins, 90)
        return float(wins[wins >= cutoff].sum() / wins.sum())

    @property
    def is_viable(self) -> bool:
        """Beklenti pozitif ve ornek anlamli mi?"""
        return self.n >= 30 and self.expectancy_r > 0

    def by_regime(self) -> dict[str, dict]:
        """Bolum 17.8: strateji BELIRLI BIR REJIMDE iyidir."""
        out: dict[str, dict] = {}
        for regime in {o.regime for o in self.outcomes}:
            rows = [o.net_r for o in self.outcomes if o.regime == regime]
            arr = np.array(rows)
            wins, losses = arr[arr > 0].sum(), -arr[arr < 0].sum()
            out[regime] = {
                "n": len(rows),
                "expectancy_r": round(float(arr.mean()), 4),
                "win_rate": round(float((arr > 0).mean()), 4),
                "profit_factor": round(float(wins / losses), 3) if losses > 0 else 999.0,
            }
        return out

    def render(self) -> str:
        if not self.outcomes:
            return f"{self.strategy}: hic sinyal uretmedi ({self.symbols_scanned} sembol tarandi)"

        verdict = "YASIYOR" if self.is_viable else "OLU"
        lines = [
            f"{self.strategy}  —  {verdict}",
            "─" * 66,
            f"  Beklenti          : {self.expectancy_r:+.4f} R / islem   <- KARAR VEREN SAYI",
            f"  Profit factor     : {self.profit_factor:.3f}",
            f"  Kazanma orani     : %{self.win_rate * 100:.1f}",
            f"  Ort. kazanc       : {self.avg_win_r:+.2f} R",
            f"  Ort. kayip        : {self.avg_loss_r:.2f} R",
            f"  R (kazanc/kayip)  : {self.reward_risk:.2f}",
            f"  En iyi islem      : {self.best_r:+.2f} R",
            f"  Kuyruk katkisi    : %{self.tail_contribution * 100:.0f} "
            f"(en iyi %10 islemin kazanctaki payi)",
            f"  Ornek             : {self.n} islem / {self.symbols_scanned} sembol",
        ]
        regimes = self.by_regime()
        if len(regimes) > 1:
            lines.append("  Rejim kirilimi:")
            for regime, stats in sorted(regimes.items(), key=lambda x: -x[1]["expectancy_r"]):
                lines.append(
                    f"    {regime:<10s} n={stats['n']:<5d} beklenti {stats['expectancy_r']:+.4f}R  "
                    f"PF {stats['profit_factor']:.2f}  kazanma %{stats['win_rate'] * 100:.0f}"
                )
        return "\n".join(lines)


def build_cross_sectional_ranks(
    data: dict[str, pd.DataFrame], lookback_column: str = "ret_20"
) -> dict[str, dict[pd.Timestamp, int]]:
    """Her tarih icin sembollerin momentum siralamasi.

    momentum_rank gibi KESITSEL stratejiler tek sembole bakarak karar
    veremez; evrenin tamamina gore siralamayi bilmeleri gerekir. Bu
    siralama olmadan strateji ya hic sinyal uretmez ya da (daha kotusu)
    her sembolu "1. sirada" sanip hepsini alir.

    Siralama KARAR CERCEVESINDEN (shift(1)) hesaplanir — yani t gunundeki
    siralama t-1 kapanisina kadarki bilgiyle kurulur, look-ahead yok.
    """
    momentum_by_date: dict[pd.Timestamp, list[tuple[str, float]]] = {}

    for ticker, frame in data.items():
        if frame is None or len(frame) < 60:
            continue
        decision = decision_frame(frame)
        if lookback_column not in decision.columns:
            continue
        timestamps = pd.to_datetime(frame["ts"], utc=True)
        values = decision[lookback_column].to_numpy()
        for ts, value in zip(timestamps, values, strict=True):
            if value is None or pd.isna(value):
                continue
            momentum_by_date.setdefault(ts, []).append((ticker, float(value)))

    ranks: dict[str, dict[pd.Timestamp, int]] = {}
    for ts, rows in momentum_by_date.items():
        rows.sort(key=lambda x: -x[1])
        for position, (ticker, _) in enumerate(rows, start=1):
            ranks.setdefault(ticker, {})[ts] = position
    return ranks


def measure_edge(
    strategy: Strategy,
    data: dict[str, pd.DataFrame],
    cost_config: CostConfig,
    max_bars: int = 60,
    warmup: int = 220,
    one_position_per_symbol: bool = True,
    cross_sectional_ranks: dict[str, dict] | None = None,
    surprise_book=None,  # noqa: ANN001 — fundamentals.SurpriseBook
    bars_per_day: float = 1.0,
) -> EdgeReport:
    """Bir stratejinin ham edge'ini olcer.

    Her sinyal SABIT 1R riskle alinir; pozisyon boyutu, kaldirac, gunluk
    limit gibi portfoy kavramlari YOKTUR. Olculen sey stratejinin
    kendisidir.

    Args:
        max_bars: bir pozisyon en fazla bu kadar mum tutulur.
        one_position_per_symbol: True ise ayni sembolde ust uste
            pozisyon acilmaz (gercekci); False ise her sinyal sayilir.
        bars_per_day: bir islem gununde kac mum var. Gunluk mumda 1,
            15dk mumda 26 (6.5 saatlik seans). Yalnizca SURE bazli
            maliyetleri (finansman, borc) dogru olceklemek icin.
    """
    report = EdgeReport(strategy=strategy.name)
    cost_model = CostModel(cost_config)

    for ticker, frame in data.items():
        if frame is None or len(frame) < warmup + 20:
            continue
        report.symbols_scanned += 1

        decision = decision_frame(frame)
        highs = frame["high"].to_numpy()
        lows = frame["low"].to_numpy()
        closes = frame["close"].to_numpy()
        opens = frame["open"].to_numpy()
        timestamps = frame["ts"].to_numpy()

        blocked_until = -1
        for i in range(warmup, len(frame) - 1):
            if one_position_per_symbol and i < blocked_until:
                continue

            row = decision.iloc[i]
            atr = row.get("atr_14")
            if atr is None or pd.isna(atr) or float(atr) <= 0:
                continue

            regime_state = detect_regime(
                adx=_f(row.get("adx")),
                atr_percentile=_f(row.get("atr_percentile")),
                ema_stack_aligned=ema_aligned(
                    _f(row.get("ema_9")), _f(row.get("ema_21")), _f(row.get("ema_50"))
                ),
                bb_width=_f(row.get("bb_width")),
            )
            ctx = MarketContext(
                ticker=ticker,
                ts=pd.Timestamp(timestamps[i]).to_pydatetime().replace(tzinfo=UTC),
                decision=row,
                regime=regime_state.regime,
                reference_price=float(opens[i]),
                extras={
                    **_rank_extras(cross_sectional_ranks, ticker, timestamps[i], len(data)),
                    **_surprise_extras(surprise_book, ticker, timestamps[i]),
                },
                relative_strength=0.0,
            )

            signal = strategy.evaluate(ctx)
            if signal is None:
                continue
            report.signals_generated += 1

            outcome = _simulate(
                signal, i, highs, lows, closes, decision, max_bars, cost_model,
                float(atr), regime_state.regime, bars_per_day,
            )
            if outcome is None:
                continue
            report.outcomes.append(outcome)
            blocked_until = i + outcome.bars_held + 1

    return report


def _simulate(
    signal: Signal,
    entry_index: int,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    decision: pd.DataFrame,
    max_bars: int,
    cost_model: CostModel,
    entry_atr: float,
    regime: Regime,
    bars_per_day: float = 1.0,
) -> TradeOutcome | None:
    """Tek bir sinyali sabit 1R riskle simule eder."""
    sign = signal.direction.sign
    entry = signal.entry_price
    stop = signal.stop_price
    risk_per_share = abs(entry - stop)
    if risk_per_share <= 0 or entry <= 0:
        return None

    peak = entry
    current_stop = stop
    exit_price = closes[min(entry_index + max_bars, len(closes) - 1)]
    exit_reason = "time"
    bars_held = 0

    for offset in range(0, max_bars + 1):
        j = entry_index + offset
        if j >= len(closes):
            break
        bars_held = offset

        hit_stop = lows[j] <= current_stop if sign > 0 else highs[j] >= current_stop
        hit_target = highs[j] >= signal.target_price if sign > 0 else lows[j] <= signal.target_price

        # KOTUMSER: ayni mumda ikisi de vurulduysa once STOP.
        if hit_stop:
            exit_price, exit_reason = current_stop, ("trail" if current_stop != stop else "stop")
            break
        if hit_target:
            exit_price, exit_reason = signal.target_price, "target"
            break

        # Takip stopu guncelle (asla geri cekilmez).
        if signal.trail_atr is not None:
            bar_atr = decision["atr_14"].iloc[j] if j < len(decision) else entry_atr
            bar_atr = float(bar_atr) if not pd.isna(bar_atr) else entry_atr
            if sign > 0:
                peak = max(peak, highs[j])
                current_stop = max(current_stop, peak - signal.trail_atr * bar_atr)
            else:
                peak = min(peak, lows[j])
                current_stop = min(current_stop, peak + signal.trail_atr * bar_atr)
    else:
        exit_price, exit_reason = closes[min(entry_index + max_bars, len(closes) - 1)], "time"

    gross_r = (exit_price - entry) * sign / risk_per_share

    # Maliyet de R birimine cevrilir: birim nominal uzerinden yuzde
    # maliyet, risk yuzdesine bolunur.
    # Tutma suresi GUN cinsinden tahakkuk eder, MUM cinsinden degil.
    # Gunluk mumda ikisi ayni sey; 15dk mumda 8 mumluk bir pozisyon
    # 8 gun degil ~0.3 gundur. `bars_per_day` olmadan gun ici islem
    # 26 kat fazla finansman odemis gorunur ve olculen sey strateji
    # degil BIRIM HATASI olur. Spread ve slipaj etkilenmez — onlar
    # sureye degil ISLEME baglidir ve gun icinde de tam odenir.
    holding_days = bars_held / bars_per_day if bars_per_day > 0 else float(bars_held)
    cost = cost_model.round_trip(
        notional=1.0, price=entry, direction=signal.direction,
        atr=entry_atr, holding_days=holding_days,
    )
    risk_fraction = risk_per_share / entry
    cost_r = cost.total_usd / risk_fraction if risk_fraction > 0 else 0.0

    return TradeOutcome(
        ticker=signal.ticker, strategy=signal.strategy, regime=regime.value,
        direction=signal.direction.value, entry=entry, exit=float(exit_price),
        stop=stop, bars_held=bars_held, r_multiple=float(gross_r),
        exit_reason=exit_reason, cost_r=float(cost_r),
    )


def _rank_extras(
    ranks: dict[str, dict] | None, ticker: str, timestamp, universe_size: int
) -> dict:
    """Kesitsel siralama baglami.

    Siralama saglanmadiysa `momentum_rank` anahtari KONULMAZ — strateji
    o zaman "siralama bilinmiyor" deyip sinyal uretmez (Bolum 10.1).
    Sahte bir siralama uydurmak, olculen edge'i anlamsiz kilardi.
    """
    if ranks is None:
        return {"momentum_universe_size": universe_size}
    ts = pd.Timestamp(timestamp)
    if ts.tzinfo is None:
        ts = ts.tz_localize("UTC")
    rank = ranks.get(ticker, {}).get(ts)
    if rank is None:
        return {"momentum_universe_size": universe_size}
    return {"momentum_rank": rank, "momentum_universe_size": universe_size}


def _surprise_extras(book, ticker: str, timestamp) -> dict:  # noqa: ANN001
    """Kazanc surprizi baglami (earnings_drift icin).

    Surpriz kitabi verilmediyse `sue` anahtari KONULMAZ ve strateji
    sinyal uretmez — uydurulmus bir SUE ile olcum yapmak, olcumu
    anlamsiz kilardi (Bolum 10.1).
    """
    if book is None:
        return {}
    day = pd.Timestamp(timestamp).date()
    # Son 3 gun icinde dosyalanmis bir surpriz var mi?
    # offset 0 (ayni gun) KASITLI olarak yok: SEC `filed` tarihi saat tasimaz;
    # seans sonrasi dosyalanan bir kazanc, o gunun acilisinda henuz kamuya
    # acik degildi (lookahead). Kabul saati bilinmedigi icin muhafazakar:
    # dosyalama ancak sonraki bar'da gorunur (days_since_filing >= 1).
    for offset in range(1, 4):
        from datetime import timedelta

        candidate = book.nearest(ticker, day - timedelta(days=offset), window_days=0)
        if candidate is not None:
            return {"sue": candidate.sue, "days_since_filing": offset}
    return {}


def _f(value) -> float | None:  # noqa: ANN001
    if value is None or pd.isna(value):
        return None
    return float(value)


def measure_random_baseline(
    data: dict[str, pd.DataFrame],
    cost_config: CostConfig,
    stop_atr: float = 2.0,
    trail_atr: float | None = 2.5,
    max_bars: int = 60,
    warmup: int = 220,
    entries_per_symbol: int = 25,
    seed: int = 31,
    bars_per_day: float = 1.0,
) -> EdgeReport:
    """PLASEBO — RASTGELE girislerle ayni cikis mantigi.

    Neden sart (Bolum 15.2 "Survivorship"):
      Evren BUGUNUN buyuk kapitalizasyonlu hisseleri. Kotu giden sirketler
      endeksten dustu ve bu listede yok. Yani evrendeki her hisse, gecmise
      bakildiginda yukari egilimlidir.

      Bu durumda "yukselene bin" mantigindaki her strateji (core_portfolio,
      momentum_rank) pozitif gorunur — ama bu bir EDGE degil, EVREN
      SECIMININ eseridir.

      Rastgele giris ayni evrende, ayni stop/takip mantigiyla ne uretiyor?
      Strateji bunu ASMIYORSA, olculen beklenti stratejiye ait degildir.
    """
    rng = np.random.default_rng(seed)
    report = EdgeReport(strategy="RASTGELE GIRIS (plasebo)")
    cost_model = CostModel(cost_config)

    for ticker, frame in data.items():
        if frame is None or len(frame) < warmup + 20:
            continue
        report.symbols_scanned += 1
        decision = decision_frame(frame)
        highs = frame["high"].to_numpy()
        lows = frame["low"].to_numpy()
        closes = frame["close"].to_numpy()
        opens = frame["open"].to_numpy()
        atrs = decision["atr_14"].to_numpy()

        low, high = warmup, len(frame) - max_bars - 2
        if high <= low:
            continue

        for i in rng.integers(low, high, size=min(entries_per_symbol, high - low)):
            atr = atrs[i]
            if not np.isfinite(atr) or atr <= 0:
                continue
            entry = float(opens[i])
            if entry <= 0:
                continue
            stop = entry - stop_atr * float(atr)
            if stop <= 0:
                continue

            signal = Signal(
                ticker=ticker, direction=Direction.LONG, entry_price=entry,
                stop_price=stop, target_price=entry + 20.0 * float(atr),
                confidence=0.5, strategy="random", strategy_version="1.0.0",
                rationale=Rationale("plasebo", "plasebo"),
                ts=pd.Timestamp(frame["ts"].iloc[i]).to_pydatetime().replace(tzinfo=UTC),
                regime=Regime.TREND, trail_atr=trail_atr,
            )
            outcome = _simulate(
                signal, int(i), highs, lows, closes, decision, max_bars,
                cost_model, float(atr), Regime.TREND, bars_per_day,
            )
            if outcome is not None:
                report.outcomes.append(outcome)

    return report


def compare_to_baseline(strategy: EdgeReport, baseline: EdgeReport) -> str:
    """Strateji beklentisini rastgele giris tabanindan ARINDIRIR."""
    net = strategy.expectancy_r - baseline.expectancy_r

    def se(report: EdgeReport) -> float:
        return float(report.r_values.std(ddof=1) / np.sqrt(report.n)) if report.n > 1 else 0.0

    se_diff = (se(strategy) ** 2 + se(baseline) ** 2) ** 0.5
    t = net / se_diff if se_diff > 0 else 0.0
    verdict = (
        "GERCEK EDGE" if t > 2.0
        else "edge YOK — beklenti evren seciminden geliyor"
    )
    return (
        f"  {strategy.strategy:<18} {strategy.expectancy_r:+.4f}R (n={strategy.n:,})\n"
        f"  {baseline.strategy:<18} {baseline.expectancy_r:+.4f}R (n={baseline.n:,})\n"
        f"  {'FARK':<18} {net:+.4f}R  t={t:+.2f}  -> {verdict}"
    )


def compare_strategies(reports: list[EdgeReport]) -> str:
    """Stratejileri tek tabloda karsilastirir."""
    lines = [
        "═" * 78,
        "HAM EDGE KARSILASTIRMASI (portfoy kisitlari olmadan)",
        "═" * 78,
        f"{'strateji':<20}{'beklenti':>11}{'PF':>8}{'kazanma':>10}{'R':>7}{'n':>7}{'durum':>12}",
        "─" * 78,
    ]
    for report in sorted(reports, key=lambda r: -r.expectancy_r):
        lines.append(
            f"{report.strategy:<20}{report.expectancy_r:>+11.4f}{report.profit_factor:>8.2f}"
            f"{report.win_rate * 100:>9.1f}%{report.reward_risk:>7.2f}{report.n:>7}"
            f"{'YASIYOR' if report.is_viable else 'OLU':>12}"
        )
    lines.append("═" * 78)
    lines.append(
        "  Beklenti > 0 olmayan bir strateji, HICBIR pozisyon boyutuyla kara gecmez."
    )
    return "\n".join(lines)
