"""Bosluk sonrasi GUN ICI sekli — suruklemenin nerede oldugu.

`gap_study.py` gunluk mumla "acilis -> kapanis" penceresini olcuyor ve
tek bir sayi veriyor. Ama o sayinin NEREDE olustugu, strateji tasarimini
tamamen degistirir:

  - Surukleme ilk 30 dakikadaysa: giris hizli olmali, tutma kisa
  - Gun boyuna yayilmissa: acilista girip kapanista cikmak yeterli
  - Sonlara toplanmissa: acilista girmek gereksiz risk

Bolum 2.1'in "5-60 dakikalik surukleme" iddiasi da ancak burada
sinanabilir. Gunluk mum bu ayrimi YAPAMAZ.

VERI SINIRI (durustce):
  Ucretsiz intraday gecmis kayan penceredir (yfinance 15dk icin ~60 gun).
  Bu yuzden orneklem kucuktur ve sonuc BIR ILK BAKISTIR, karar degil.
  Birikim surdukce (scripts/accumulate_intraday.py) orneklem buyur.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from src.utils.session_lookup import next_session_after

# Seans, ET (America/New_York) yerel dakika cinsinden. UTC karsiligi yazin
# (EDT) 13:30-20:00, kisin (EST) 14:30-21:00 oldugundan sabit UTC dakikasi
# kisin yanlis kovalar; siniflandirma ET yerel saatine gore yapilir
# (gap_study.py ile ayni desen). Saat dilimsiz damgalar UTC kabul edilir.
SESSION_OPEN_MIN = 9 * 60 + 30
SESSION_CLOSE_MIN = 16 * 60
_ET = ZoneInfo("America/New_York")

# Kapanis sonrasi esigi: ET yerel saati (15:00 ET = kapanistan 1 saat once;
# eski 19:00 UTC'nin yaz karsiligi).
DEFAULT_AFTER_HOURS_ET_HOUR = 15


def _regular_session_bars(bars: pd.DataFrame) -> pd.DataFrame:
    """Normal seans mumlari; `_day` = ET seans tarihi, `_minute` = ET dakikasi."""
    ts = pd.to_datetime(bars["ts"], utc=True).dt.tz_convert(_ET)
    bars = bars.assign(_day=ts.dt.date, _minute=ts.dt.hour * 60 + ts.dt.minute)
    return bars[(bars["_minute"] >= SESSION_OPEN_MIN) & (bars["_minute"] < SESSION_CLOSE_MIN)]


def _et_hour(stamp) -> int:  # noqa: ANN001
    aware = stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)
    return aware.astimezone(_ET).hour


@dataclass(frozen=True)
class IntradayGapEvent:
    """Bir bosluk ve onu izleyen gun ici getiri egrisi."""

    ticker: str
    session_date: date
    gap_pct: float
    """close(T-1) -> open(T). ISLENEMEZ."""
    bar_returns: np.ndarray
    """Acilistan itibaren mum bazinda getiriler (15dk)."""
    bar_minutes: np.ndarray
    """Her mumun acilistan itibaren gectigi dakika."""

    @property
    def gap_direction(self) -> int:
        return 1 if self.gap_pct >= 0 else -1

    def cumulative_at(self, minutes: int) -> float:
        """Acilistan `minutes` dakika sonraki kumulatif getiri."""
        mask = self.bar_minutes <= minutes
        if not mask.any():
            return 0.0
        return float(np.sum(self.bar_returns[mask]))

    def continuation_at(self, minutes: int) -> float:
        """Bosluk YONUNDE devam. Pozitif = devam, negatif = geri alim."""
        return self.cumulative_at(minutes) * self.gap_direction


@dataclass
class IntradayGapResult:
    label: str
    events: list[IntradayGapEvent] = field(default_factory=list)
    checkpoints: tuple[int, ...] = (15, 30, 60, 120, 240, 390)

    @property
    def n(self) -> int:
        return len(self.events)

    @staticmethod
    def _stat(values: list[float]) -> dict:
        arr = np.array(values, dtype=float)
        arr = arr[np.isfinite(arr)]
        if len(arr) < 2:
            return {"mean": 0.0, "t": 0.0, "hit": 0.0, "n": len(arr)}
        se = arr.std(ddof=1) / np.sqrt(len(arr))
        return {
            "mean": float(arr.mean()),
            "t": float(arr.mean() / se) if se > 0 else 0.0,
            "hit": float((arr > 0).mean()),
            "n": len(arr),
        }

    def continuation_curve(self) -> dict[int, dict]:
        """Her kontrol noktasinda bosluk yonunde devam."""
        return {
            minutes: self._stat([e.continuation_at(minutes) for e in self.events])
            for minutes in self.checkpoints
        }

    def marginal_curve(self) -> dict[int, dict]:
        """Iki kontrol noktasi ARASINDAKI katki.

        Kumulatif egri yaniltir: son degeri yuksekse tum pencere iyi
        gorunur. Marjinal egri, katkinin NEREDE olustugunu gosterir —
        strateji tasarimini belirleyen sey budur.
        """
        out: dict[int, dict] = {}
        previous = 0
        for minutes in self.checkpoints:
            out[minutes] = self._stat([
                e.continuation_at(minutes) - e.continuation_at(previous)
                for e in self.events
            ])
            previous = minutes
        return out

    def render(self) -> str:
        if not self.events:
            return f"{self.label}: olay yok"

        gaps = np.array([abs(e.gap_pct) for e in self.events])
        lines = [
            f"{self.label}  (n={self.n})",
            f"  ortalama |bosluk| : %{gaps.mean() * 100:.2f}",
            "─" * 74,
            f"{'dakika':<10}{'kumulatif':>14}{'t':>8}{'marjinal':>14}{'t':>8}{'isabet':>10}",
            "─" * 74,
        ]
        cumulative = self.continuation_curve()
        marginal = self.marginal_curve()
        for minutes in self.checkpoints:
            c, m = cumulative[minutes], marginal[minutes]
            mark = "  <-" if abs(m["t"]) > 2.0 else ""
            lines.append(
                f"{minutes:<10}%{c['mean'] * 100:>+13.3f}{c['t']:>+8.2f}"
                f"%{m['mean'] * 100:>+13.3f}{m['t']:>+8.2f}{m['hit'] * 100:>9.0f}%{mark}"
            )
        return "\n".join(lines)


def build_intraday_events(
    calendar,  # noqa: ANN001 — EventCalendar
    intraday: dict[str, pd.DataFrame],
    daily: dict[str, pd.DataFrame],
    after_hours_from_et_hour: int = DEFAULT_AFTER_HOURS_ET_HOUR,
    filter_fn=None,  # noqa: ANN001
    min_abs_gap: float = 0.0,
    after_hours_from_utc_hour: int | None = None,
) -> list[IntradayGapEvent]:
    """Kapanis sonrasi dosyalamalari gun ici egrilere cevirir.

    Args:
        after_hours_from_et_hour: ET yerel saati; dosyalama bu saatten
            sonra ise "kapanis sonrasi" sayilir (varsayilan 15).
        after_hours_from_utc_hour: ESKI parametre (geriye uyumluluk).
            Verilirse yaz-esdegeri ET saatine cevrilir (UTC - 4); kisin
            UTC'ye sabitlenmez. Yeni kodda `after_hours_from_et_hour` kullanin.
        intraday: ticker -> 15dk mumlar.
        daily: ticker -> gunluk mumlar (bosluk hesabi icin onceki kapanis).
    """
    if after_hours_from_utc_hour is not None:
        after_hours_from_et_hour = after_hours_from_utc_hour - 4
    events: list[IntradayGapEvent] = []

    for ticker, bars in intraday.items():
        by_date = calendar.by_ticker.get(ticker)
        daily_frame = daily.get(ticker)
        if not by_date or bars is None or daily_frame is None or bars.empty:
            continue

        # Yalnizca normal seans mumlari (ET'ye gore, DST-dogru).
        bars = _regular_session_bars(bars)
        if bars.empty:
            continue
        by_session = {d: g for d, g in bars.groupby("_day")}

        daily_days = pd.to_datetime(daily_frame["ts"], utc=True).dt.date.tolist()
        daily_index = {d: i for i, d in enumerate(daily_days)}
        daily_closes = daily_frame["close"].to_numpy()

        for filing_date, filings in by_date.items():
            selected = [f for f in filings if filter_fn is None or filter_fn(f)]
            if not selected:
                continue
            stamps = [f.acceptance_datetime for f in selected if f.acceptance_datetime]
            if not stamps or max(_et_hour(t) for t in stamps) < after_hours_from_et_hour:
                continue

            # Dosyalama gununden SONRAKI ilk seans — SINIRLI ileri bakis.
            #
            # Naif `min(d for d in by_session if d > filing_date)` kalibi,
            # intraday penceresinden ONCEKI tum dosyalamalari pencerenin
            # ILK gunune eslerdi (olculen: 210 olay yerine 8.654).
            session_date = next_session_after(list(by_session), filing_date)
            if session_date is None:
                continue
            session = by_session[session_date].sort_values("_minute")
            if len(session) < 4:
                continue

            prior_index = daily_index.get(filing_date)
            if prior_index is None:
                continue
            prior_close = float(daily_closes[prior_index])
            session_open = float(session["open"].iloc[0])
            if prior_close <= 0 or session_open <= 0:
                continue

            gap = session_open / prior_close - 1
            if abs(gap) < min_abs_gap:
                continue

            closes = session["close"].to_numpy()
            # Mum getirileri: ilk mum acilistan kapanisa, sonrakiler
            # onceki kapanistan.
            returns = np.empty(len(closes))
            returns[0] = closes[0] / session_open - 1
            if len(closes) > 1:
                returns[1:] = closes[1:] / closes[:-1] - 1

            events.append(
                IntradayGapEvent(
                    ticker=ticker,
                    session_date=session_date,
                    gap_pct=gap,
                    bar_returns=returns,
                    bar_minutes=(session["_minute"].to_numpy() - SESSION_OPEN_MIN + 15),
                )
            )

    return events


def build_placebo_intraday(
    intraday: dict[str, pd.DataFrame],
    daily: dict[str, pd.DataFrame],
    n_per_symbol: int = 20,
    min_abs_gap: float = 0.0,
    seed: int = 19,
) -> list[IntradayGapEvent]:
    """PLASEBO — olay OLMAYAN gunlerin bosluklari.

    Zorunlu: bu evren survivorship tasidigi icin herhangi bir bosluk
    sonrasi da devam gorunebilir. Olay etkisi ancak bu tabandan arta
    kalan kisimdir.
    """
    rng = np.random.default_rng(seed)
    events: list[IntradayGapEvent] = []

    for ticker, bars in intraday.items():
        daily_frame = daily.get(ticker)
        if bars is None or daily_frame is None or bars.empty:
            continue

        bars = _regular_session_bars(bars)
        if bars.empty:
            continue

        sessions = sorted(bars["_day"].unique())
        daily_index = {
            d: i for i, d in enumerate(pd.to_datetime(daily_frame["ts"], utc=True).dt.date)
        }
        daily_closes = daily_frame["close"].to_numpy()

        chosen = rng.choice(
            len(sessions), size=min(n_per_symbol, len(sessions)), replace=False
        )
        for pos in chosen:
            session_date = sessions[int(pos)]
            session = bars[bars["_day"] == session_date].sort_values("_minute")
            if len(session) < 4:
                continue

            index = daily_index.get(session_date)
            if index is None or index == 0:
                continue
            prior_close = float(daily_closes[index - 1])
            session_open = float(session["open"].iloc[0])
            if prior_close <= 0 or session_open <= 0:
                continue

            gap = session_open / prior_close - 1
            if abs(gap) < min_abs_gap:
                continue

            closes = session["close"].to_numpy()
            returns = np.empty(len(closes))
            returns[0] = closes[0] / session_open - 1
            if len(closes) > 1:
                returns[1:] = closes[1:] / closes[:-1] - 1

            events.append(
                IntradayGapEvent(
                    ticker=ticker,
                    session_date=session_date,
                    gap_pct=gap,
                    bar_returns=returns,
                    bar_minutes=(session["_minute"].to_numpy() - SESSION_OPEN_MIN + 15),
                )
            )

    return events


def compare(
    event: IntradayGapResult, placebo: IntradayGapResult, minutes: int
) -> str:
    """Olay etkisini plasebodan arindirilmis olarak raporlar."""
    e = event.continuation_curve()[minutes]
    p = placebo.continuation_curve()[minutes]
    net = e["mean"] - p["mean"]

    se_e = abs(e["mean"] / e["t"]) if e["t"] else 0.0
    se_p = abs(p["mean"] / p["t"]) if p["t"] else 0.0
    se = (se_e**2 + se_p**2) ** 0.5
    t = net / se if se > 0 else 0.0

    if abs(t) <= 2.0:
        verdict = "anlamsiz"
    elif net > 0:
        verdict = "ISLENEBILIR OLAY ETKISI"
    else:
        verdict = "TERS ETKI"
    return (
        f"  {minutes:>4} dk: olay %{e['mean'] * 100:+.3f} (n={e['n']}) | "
        f"plasebo %{p['mean'] * 100:+.3f} (n={p['n']}) | "
        f"FARK %{net * 100:+.3f} t={t:+.2f} -> {verdict}"
    )
