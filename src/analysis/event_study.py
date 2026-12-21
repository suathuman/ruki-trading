"""Olay calismasi — "ikinci dalga" tezinin sinandigi yer (Bolum 2.1).

Bolum 2.1'in merkezi iddiasi:

  "Hiz yarisi kaybedilmistir... Ruki IKINCI DALGADA kazanir: haber
   sokundan sonraki 5-60 dakikalik SURUKLENME. Akademik literaturde
   belgelenmis (post-earnings announcement drift). Mikrosaniye
   gerektirmez."

Bu modul o iddiayi olcer. Yontem klasik olay calismasi (event study):

  1. Olay gunu t=0 olarak isaretlenir
  2. t-N ... t+M penceresinde ANORMAL getiri olculur
     anormal = sembol getirisi - beta x endeks getirisi
  3. Kumulatif anormal getiri (CAR) olay tipine gore gruplanir

Neden anormal getiri, ham getiri degil (Bolum 17.4):
  Boga piyasasinda her olay sonrasi fiyat yukselir. Ham getiriye bakan
  bir analiz, piyasanin yukselmesini "haber etkisi" sanir. Beta
  duzeltmesi olmadan olculen her drift sahtedir.

Neden bu, backtest'ten ONCE gelir:
  Backtest bir stratejinin PARAYA cevrilebilirligini olcer; olay
  calismasi ORTADA BIR OLGU OLUP OLMADIGINI olcer. Olgu yoksa strateji
  yazmak zaman kaybidir; varsa, strateji tasarimi olcumun gosterdigi
  pencereye gore yapilir.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from src.data.news.edgar_historical import ITEM_CATALOG, EventCalendar
from src.utils.session_lookup import session_index

SE_REL_TOL = 1e-12


def _se_is_usable(se: float, mean: float) -> bool:
    """Standart hata gercekten > 0 mi, yoksa float gurultusu mu?

    Sabit bir seride std ~1e-17 cikar; `se > 0` bunu gecirip t ~ 1e16
    uretir. Ortalamanin buyuklugune gore GORECELI esik kullanilir.
    """
    return bool(np.isfinite(se) and se > SE_REL_TOL * max(1.0, abs(mean)))


@dataclass
class EventWindow:
    """Tek bir olayin cevresindeki anormal getiriler."""

    ticker: str
    event_date: date
    item_codes: tuple[str, ...]
    abnormal_returns: np.ndarray
    """t-pre ... t+post araligindaki gunluk anormal getiriler."""
    pre_days: int
    post_days: int
    volume_ratio: float
    """Olay gunundeki hacim / 20 gunluk ortalama."""

    @property
    def event_day_return(self) -> float:
        """t=0 anormal getirisi — ILK dalga."""
        idx = self.pre_days
        return float(self.abnormal_returns[idx]) if idx < len(self.abnormal_returns) else 0.0

    def drift(self, days: int) -> float:
        """t+1 ... t+days kumulatif anormal getirisi — IKINCI DALGA.

        t=0 KASITLI olarak haric: ilk dalga ko-lokasyondaki oyuncularin;
        Ruki'nin iddiasi sonrasindaki suruklenmedir (Bolum 2.1).
        """
        start = self.pre_days + 1
        end = min(start + days, len(self.abnormal_returns))
        if start >= end:
            return 0.0
        return float(np.sum(self.abnormal_returns[start:end]))

    @property
    def signed_drift_5d(self) -> float:
        """Olay gunu yonune GORE 5 gunluk surukleme.

        Bu, news_reaction'in gercek tezidir: "olay gunu yukari hareket
        ettiyse, sonraki gunlerde de yukari devam eder mi?"
        """
        sign = 1.0 if self.event_day_return >= 0 else -1.0
        return self.drift(5) * sign


@dataclass
class EventStudyResult:
    """Bir olay tipinin toplu analizi."""

    label: str
    windows: list[EventWindow] = field(default_factory=list)
    pre_days: int = 5
    post_days: int = 20

    @property
    def n(self) -> int:
        return len(self.windows)

    def mean_car(self) -> np.ndarray:
        """Ortalama kumulatif anormal getiri egrisi."""
        if not self.windows:
            return np.array([])
        matrix = np.vstack([w.abnormal_returns for w in self.windows])
        return np.cumsum(matrix.mean(axis=0))

    def _stat(self, values: list[float]) -> dict:
        arr = np.array(values, dtype=float)
        arr = arr[np.isfinite(arr)]
        if len(arr) < 2:
            return {"mean": 0.0, "t_stat": 0.0, "hit_rate": 0.0, "n": len(arr)}
        mean = float(arr.mean())
        se = arr.std(ddof=1) / np.sqrt(len(arr))
        return {
            "mean": mean,
            "t_stat": float(mean / se) if _se_is_usable(se, mean) else 0.0,
            "hit_rate": float((arr > 0).mean()),
            "n": len(arr),
        }

    def _se(self, values: list[float]) -> float:
        """Ortalamanin standart hatasi (sonlu degerler; <2 gozlemde 0)."""
        arr = np.array(values, dtype=float)
        arr = arr[np.isfinite(arr)]
        if len(arr) < 2:
            return 0.0
        return float(arr.std(ddof=1) / np.sqrt(len(arr)))

    def drift_se(self, days: int) -> float:
        return self._se([w.drift(days) for w in self.windows])

    def event_day(self) -> dict:
        return self._stat([w.event_day_return for w in self.windows])

    def drift_stats(self, days: int) -> dict:
        return self._stat([w.drift(days) for w in self.windows])

    def signed_drift_stats(self, days: int = 5) -> dict:
        """Olay gunu yonune gore surukleme — ASIL TEST."""
        return self._stat([
            w.drift(days) * (1.0 if w.event_day_return >= 0 else -1.0)
            for w in self.windows
        ])

    @property
    def has_drift(self) -> bool:
        """Istatistiksel olarak anlamli bir ikinci dalga var mi?

        |t| > 2.0 kabaca p < 0.05'e karsilik gelir. Bu TEK BASINA
        yeterli degildir (coklu test duzeltmesi ayrica uygulanir) ama
        "bakmaya deger mi" sorusunun esigidir.
        """
        stats = self.signed_drift_stats(5)
        return stats["n"] >= 30 and abs(stats["t_stat"]) > 2.0

    def render(self) -> str:
        if self.n == 0:
            return f"{self.label}: olay yok"

        ev = self.event_day()
        lines = [
            f"{self.label}  (n={self.n})",
            f"  olay gunu (ilk dalga)   : %{ev['mean'] * 100:+.3f}  t={ev['t_stat']:+.2f}",
        ]
        for days in (1, 3, 5, 10, 20):
            d = self.drift_stats(days)
            lines.append(
                f"  t+1..t+{days:<2d} surukleme     : %{d['mean'] * 100:+.3f}  "
                f"t={d['t_stat']:+.2f}  isabet %{d['hit_rate'] * 100:.0f}"
            )
        sd = self.signed_drift_stats(5)
        marker = "  <- IKINCI DALGA VAR" if abs(sd["t_stat"]) > 2.0 else ""
        lines.append(
            f"  YON-DUZELTILMIS t+1..t+5 : %{sd['mean'] * 100:+.3f}  "
            f"t={sd['t_stat']:+.2f}  isabet %{sd['hit_rate'] * 100:.0f}{marker}"
        )
        return "\n".join(lines)


def compute_abnormal_returns(
    prices: pd.DataFrame,
    benchmark: pd.DataFrame,
    beta_window: int = 120,
) -> pd.DataFrame:
    """Beta duzeltmeli anormal getiri serisi.

    anormal_t = getiri_t - beta * endeks_getirisi_t

    Beta, olaydan ONCEKI pencerede tahmin edilir (kayan). Olay
    donemindeki veriyi beta tahminine katmak, olayin kendisini normale
    saymak olurdu.
    """
    merged = prices[["ts", "close"]].merge(
        benchmark[["ts", "close"]], on="ts", how="inner", suffixes=("", "_bench")
    )
    if len(merged) < beta_window + 20:
        return pd.DataFrame()

    merged["ret"] = merged["close"].pct_change()
    merged["ret_bench"] = merged["close_bench"].pct_change()

    # Kayan beta: shift(1) ile olay gununu haric tut.
    cov = merged["ret"].rolling(beta_window).cov(merged["ret_bench"]).shift(1)
    var = merged["ret_bench"].rolling(beta_window).var().shift(1)
    merged["beta"] = (cov / var.replace(0.0, np.nan)).clip(-3, 3).fillna(1.0)
    merged["abnormal"] = merged["ret"] - merged["beta"] * merged["ret_bench"]
    return merged[["ts", "ret", "ret_bench", "beta", "abnormal"]].dropna().reset_index(drop=True)


def run_event_study(
    calendar: EventCalendar,
    data: dict[str, pd.DataFrame],
    benchmark: pd.DataFrame,
    volume_lookback: int = 20,
    pre_days: int = 5,
    post_days: int = 20,
    filter_fn=None,  # noqa: ANN001
    label: str = "tum olaylar",
) -> EventStudyResult:
    """Olay calismasini kosar.

    Args:
        filter_fn: `Filing -> bool`. Yalnizca True donen olaylar dahil
            edilir (ornegin `lambda f: f.is_earnings`).
    """
    result = EventStudyResult(label=label, pre_days=pre_days, post_days=post_days)

    for ticker, frame in data.items():
        events = calendar.by_ticker.get(ticker)
        if not events or frame is None or len(frame) < 200:
            continue

        abnormal = compute_abnormal_returns(frame, benchmark)
        if abnormal.empty:
            continue

        # Tarih -> indeks haritasi (O(1) arama).
        abnormal["day"] = pd.to_datetime(abnormal["ts"], utc=True).dt.date
        day_to_idx = {d: i for i, d in enumerate(abnormal["day"])}

        volumes = frame["volume"].to_numpy()
        vol_ma = pd.Series(volumes).rolling(volume_lookback, min_periods=5).mean().to_numpy()
        frame_days = {d: i for i, d in enumerate(pd.to_datetime(frame["ts"], utc=True).dt.date)}

        series = abnormal["abnormal"].to_numpy()

        for event_date, filings in events.items():
            selected = [f for f in filings if filter_fn is None or filter_fn(f)]
            if not selected:
                continue

            # Sinirli ileri bakis (bkz. utils/session_lookup).
            idx = session_index(day_to_idx, event_date)
            if idx is None:
                continue

            start, end = idx - pre_days, idx + post_days + 1
            if start < 0 or end > len(series):
                continue

            fi = frame_days.get(event_date)
            vol_ratio = 1.0
            if fi is not None and fi < len(vol_ma) and vol_ma[fi] and vol_ma[fi] > 0:
                vol_ratio = float(volumes[fi] / vol_ma[fi])

            result.windows.append(
                EventWindow(
                    ticker=ticker,
                    event_date=event_date,
                    item_codes=tuple(c for f in selected for c in f.item_codes),
                    abnormal_returns=series[start:end],
                    pre_days=pre_days,
                    post_days=post_days,
                    volume_ratio=vol_ratio,
                )
            )

    return result


def run_placebo_study(
    data: dict[str, pd.DataFrame],
    benchmark: pd.DataFrame,
    n_events_per_symbol: int = 30,
    pre_days: int = 5,
    post_days: int = 20,
    seed: int = 17,
) -> EventStudyResult:
    """PLASEBO KONTROLU — olay OLMAYAN rastgele gunlerde ayni olcum.

    Neden sart (Bolum 15.2 "Survivorship" tuzagi):
      Evren BUGUNUN buyuk kapitalizasyonlu hisselerinden olusuyor ve
      gecmise dogru bakiliyor. Kotu giden sirketler endeksten dustu ve
      bu listede YOK. Dolayisiyla evrendeki her hissenin gecmisinde
      yapisal bir pozitif surukleme vardir.

      Bu durumda olay sonrasi olculen her pozitif anormal getiri, olayin
      degil EVREN SECIMININ eseri olabilir. Plasebo testi farki soyler:

        olay etkisi = olay_gunleri_suruklemesi - rastgele_gunler_suruklemesi

      Plasebo da ayni suruklemeyi gosteriyorsa, "ikinci dalga" diye
      olculen sey bir yanilsamadir.
    """
    rng = np.random.default_rng(seed)
    result = EventStudyResult(
        label="PLASEBO (rastgele gunler, olay YOK)", pre_days=pre_days, post_days=post_days
    )

    for ticker, frame in data.items():
        if frame is None or len(frame) < 260:
            continue
        abnormal = compute_abnormal_returns(frame, benchmark)
        if abnormal.empty:
            continue
        series = abnormal["abnormal"].to_numpy()

        # Plasebo pencereleri GERCEK hacim oranini tasimali; aksi halde
        # kosullu karsilastirma (buyuk hareket + hacim) elmayla armut
        # olur ve plasebo tum filtrelerden elenir.
        abnormal["day"] = pd.to_datetime(abnormal["ts"], utc=True).dt.date
        frame_days = {d: i for i, d in enumerate(pd.to_datetime(frame["ts"], utc=True).dt.date)}
        volumes = frame["volume"].to_numpy()
        vol_ma = pd.Series(volumes).rolling(20, min_periods=5).mean().to_numpy()

        low, high = pre_days, len(series) - post_days - 1
        if high <= low:
            continue

        for idx in rng.integers(low, high, size=min(n_events_per_symbol, high - low)):
            day = abnormal["day"].iloc[idx]
            fi = frame_days.get(day)
            vol_ratio = 1.0
            if fi is not None and fi < len(vol_ma) and vol_ma[fi] and vol_ma[fi] > 0:
                vol_ratio = float(volumes[fi] / vol_ma[fi])
            result.windows.append(
                EventWindow(
                    ticker=ticker,
                    event_date=day,
                    item_codes=(),
                    abnormal_returns=series[idx - pre_days : idx + post_days + 1],
                    pre_days=pre_days,
                    post_days=post_days,
                    volume_ratio=vol_ratio,
                )
            )
    return result


def compare_to_placebo(event: EventStudyResult, placebo: EventStudyResult, days: int = 20) -> str:
    """Olay etkisini plasebodan ARINDIRILMIS olarak raporlar."""
    e = event.drift_stats(days)
    p = placebo.drift_stats(days)
    net = e["mean"] - p["mean"]

    # Iki ortalama arasindaki farkin t-istatistigi (Welch).
    # SE gercek dagilimdan alinir (|mean/t| ile geri cikarmak, ortalama 0
    # iken SE'yi sifira cokertir).
    se_e = event.drift_se(days)
    se_p = placebo.drift_se(days)
    se_diff = (se_e**2 + se_p**2) ** 0.5
    t_diff = net / se_diff if _se_is_usable(se_diff, net) else 0.0

    verdict = (
        "OLAY ETKISI VAR" if abs(t_diff) > 2.0
        else "olay etkisi YOK — surukleme evren seciminden geliyor"
    )
    return "\n".join([
        f"  olay    t+1..t+{days}: %{e['mean'] * 100:+.3f}  (t={e['t_stat']:+.2f}, n={e['n']:,})",
        f"  plasebo t+1..t+{days}: %{p['mean'] * 100:+.3f}  (t={p['t_stat']:+.2f}, n={p['n']:,})",
        f"  FARK               : %{net * 100:+.3f}  t={t_diff:+.2f}  -> {verdict}",
    ])


def conditional_study(
    study: EventStudyResult,
    min_abs_move: float = 0.02,
    min_volume_ratio: float = 2.0,
    label_suffix: str = "",
) -> EventStudyResult:
    """news_reaction'in GERCEK giris kosuluyla filtrelenmis olay kumesi.

    Bolum 9.2/4: strateji uc kosul birden arar —
      1. haber skoru (olay var)
      2. hacim patlamasi
      3. FIYAT TEYIDI (olay gunu anlamli hareket)

    "Herhangi bir 8-K" testi bu ucunden yalnizca birincisini kullanir ve
    stratejiye haksizlik eder. Bu fonksiyon adil testi kurar: yalnizca
    stratejinin gercekten islem acacagi olaylar.
    """
    filtered = EventStudyResult(
        label=f"{study.label} + hareket>%{min_abs_move * 100:.0f} + hacim>{min_volume_ratio:.0f}x{label_suffix}",
        pre_days=study.pre_days,
        post_days=study.post_days,
    )
    filtered.windows = [
        w for w in study.windows
        if abs(w.event_day_return) >= min_abs_move and w.volume_ratio >= min_volume_ratio
    ]
    return filtered


def study_by_item(
    calendar: EventCalendar,
    data: dict[str, pd.DataFrame],
    benchmark: pd.DataFrame,
    min_events: int = 30,
) -> list[EventStudyResult]:
    """Her 8-K item kodu icin ayri olay calismasi.

    Ayirmanin sebebi: kazanc aciklamasi (2.02) ile yonetici ayrilisi
    (5.02) tamamen farkli fiyat tepkileri uretir. Hepsini "8-K" diye tek
    kovaya koymak, varsa bile sinyali gurultuye gomer.
    """
    results = []
    for code, (description, _, _) in ITEM_CATALOG.items():
        study = run_event_study(
            calendar, data, benchmark,
            filter_fn=lambda f, c=code: c in f.item_codes,
            label=f"{code} — {description}",
        )
        if study.n >= min_events:
            results.append(study)
    return sorted(results, key=lambda r: -abs(r.signed_drift_stats(5)["t_stat"]))
