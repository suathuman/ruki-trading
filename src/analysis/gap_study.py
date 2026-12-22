"""Boşluk (gap) çalışması — GERCEKTEN ISLENEBILIR pencerenin olculmesi.

YAPISAL KESIF (verinin kendisinden):
  8-K dosyalamalari ezici cogunlukla 20:00-20:20 UTC'de yapiliyor —
  yani 16:00-16:20 ET, PIYASA KAPANISINDAN HEMEN SONRA.

  Bu, olay calismasinin (event_study.py) neden yon bulamadigini
  acikliyor: "olay gunu getirisi" diye olculen sey aslinda GECE
  BOSLUGUDUR ve siz islem yapamadan olusur. Ko-lokasyondaki oyuncular
  degil, TAKVIM sizi disarida birakir.

  Ruki'nin gercekten islem yapabilecegi tek pencere:
      dosyalama (T, kapanis sonrasi)
        -> bosluk (T+1 acilisi)   <- BURAYA GIRILEMEZ
        -> T+1 acilis..kapanis    <- ISLENEBILIR PENCERE
        -> T+2, T+3 ...           <- devam

Bolum 2.1'in tezi bu cerceveye oturtuldugunda somut bir soru olur:
  "Gece boslugundan sonra, gun ici devam eder mi?"

Bu, gunluk mumla test edilebilir ve intraday veri gerektirmez.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class GapEvent:
    """Kapanis sonrasi bir dosyalamayi izleyen bosluk ve sonrasi."""

    ticker: str
    filing_date: date
    """Olay gunu T: kabul zamaninin ET takvim gunu (EDGAR filingDate DEGIL;
    17:30 ET sonrasi kabullerde EDGAR bir sonraki is gununu yazar)."""
    next_session: date
    gap_pct: float
    """close(T) -> open(T+1). ISLENEMEZ — bilgi amacli."""
    intraday_pct: float
    """open(T+1) -> close(T+1). ILK ISLENEBILIR pencere."""
    day2_pct: float
    """close(T+1) -> close(T+2). Devam."""
    day5_pct: float
    """close(T+1) -> close(T+5)."""
    volume_ratio: float
    item_codes: tuple[str, ...] = ()
    is_earnings: bool = False

    @property
    def gap_direction(self) -> int:
        return 1 if self.gap_pct >= 0 else -1

    @property
    def continuation_intraday(self) -> float:
        """Bosluk YONUNDE gun ici devam.

        Pozitif = bosluk yonu surdu (momentum).
        Negatif = bosluk geri alindi (ortalamaya donus / fade).

        news_reaction momentum varsayar; bu sayi negatifse strateji
        TERS yonde tasarlanmis demektir.
        """
        return self.intraday_pct * self.gap_direction

    @property
    def continuation_day5(self) -> float:
        return self.day5_pct * self.gap_direction


@dataclass
class GapStudyResult:
    label: str
    events: list[GapEvent] = field(default_factory=list)

    @property
    def n(self) -> int:
        return len(self.events)

    @staticmethod
    def _stat(values: list[float]) -> dict:
        arr = np.array(values, dtype=float)
        arr = arr[np.isfinite(arr)]
        if len(arr) < 2:
            return {"mean": 0.0, "t": 0.0, "hit": 0.0, "n": len(arr), "median": 0.0}
        se = arr.std(ddof=1) / np.sqrt(len(arr))
        return {
            "mean": float(arr.mean()),
            "median": float(np.median(arr)),
            "t": float(arr.mean() / se) if se > 0 else 0.0,
            "hit": float((arr > 0).mean()),
            "n": len(arr),
        }

    def gap(self) -> dict:
        return self._stat([e.gap_pct for e in self.events])

    def abs_gap(self) -> dict:
        return self._stat([abs(e.gap_pct) for e in self.events])

    def continuation(self, horizon: str = "intraday") -> dict:
        """Bosluk yonunde devam istatistigi — ASIL SORU."""
        getter = {
            "intraday": lambda e: e.continuation_intraday,
            "day2": lambda e: e.day2_pct * e.gap_direction,
            "day5": lambda e: e.continuation_day5,
        }[horizon]
        return self._stat([getter(e) for e in self.events])

    def render(self) -> str:
        if self.n == 0:
            return f"{self.label}: olay yok"

        g, ag = self.gap(), self.abs_gap()
        lines = [
            f"{self.label}  (n={self.n})",
            f"  gece boslugu (ISLENEMEZ)  : ort %{g['mean'] * 100:+.3f}  "
            f"|mutlak| %{ag['mean'] * 100:.3f}",
        ]
        for horizon, label in (
            ("intraday", "T+1 acilis->kapanis"),
            ("day2", "T+1 kapanis->T+2"),
            ("day5", "T+1 kapanis->T+5"),
        ):
            c = self.continuation(horizon)
            marker = ""
            if abs(c["t"]) > 2.0 and c["n"] >= 30:
                marker = "  <- ANLAMLI DEVAM" if c["mean"] > 0 else "  <- ANLAMLI GERI ALIM"
            lines.append(
                f"  {label:<24s}: %{c['mean'] * 100:+.3f}  t={c['t']:+.2f}  "
                f"isabet %{c['hit'] * 100:.0f}{marker}"
            )
        return "\n".join(lines)


# Borsa seansi, ABD Dogu saati (ET) yerel dakikasi cinsinden: 09:30-16:00 ET.
# UTC karsiligi yaz (EDT) 13:30-20:00, kis (EST) 14:30-21:00 oldugundan
# siniflandirma DST'ye gore degil, ET yerel saatine gore yapilir.
SESSION_OPEN_MIN = 9 * 60 + 30
SESSION_CLOSE_MIN = 16 * 60
_ET = ZoneInfo("America/New_York")


def filing_time_distribution(calendar) -> dict:  # noqa: ANN001
    """Dosyalamalarin ISLEM YAPILABILIRLIGE gore dagilimi.

    Bu dagilim, haber tabanli bir stratejinin TAVANINI belirler:
    piyasa kapaliyken yayinlanan bir haberde "5-60 dakikalik surukleme"
    yakalanamaz — fiyat siz islem yapamadan bosluk yapar.

    Bolum 2.1 hiz yarisinin ko-lokasyon yuzunden kaybedildigini soyluyor.
    Olcum daha temel bir engel gosteriyor: TAKVIM. Haberlerin cogu,
    kimsenin islem yapamadigi saatlerde yayinlaniyor.
    """
    buckets = {"acilis_oncesi": 0, "seans_ici": 0, "kapanis_sonrasi": 0, "zamansiz": 0}
    for days in calendar.by_ticker.values():
        for filings in days.values():
            for filing in filings:
                ts = filing.acceptance_datetime
                if ts is None:
                    buckets["zamansiz"] += 1
                    continue
                # Saat dilimsiz damga UTC kabul edilir (edgar_historical ile ayni).
                ts_et = (ts if ts.tzinfo else ts.replace(tzinfo=UTC)).astimezone(_ET)
                minutes = ts_et.hour * 60 + ts_et.minute
                if minutes < SESSION_OPEN_MIN:
                    buckets["acilis_oncesi"] += 1
                elif minutes < SESSION_CLOSE_MIN:
                    buckets["seans_ici"] += 1
                else:
                    buckets["kapanis_sonrasi"] += 1

    total = sum(buckets.values()) or 1
    tradeable = buckets["seans_ici"]
    return {
        **buckets,
        "toplam": total,
        "islem_yapilabilir_oran": tradeable / total,
        "piyasa_kapali_oran": (buckets["acilis_oncesi"] + buckets["kapanis_sonrasi"]) / total,
    }


def render_timing(distribution: dict) -> str:
    total = distribution["toplam"]

    def pct(key: str) -> float:
        return 100.0 * distribution[key] / total

    lines = [
        "DOSYALAMA ZAMANLAMASI — haber stratejisinin YAPISAL TAVANI",
        "─" * 66,
        f"  acilis oncesi (<09:30 ET)   : {distribution['acilis_oncesi']:>6,}  %{pct('acilis_oncesi'):.1f}",
        f"  SEANS ICI (09:30-16:00 ET)  : {distribution['seans_ici']:>6,}  %{pct('seans_ici'):.1f}"
        "   <- yalnizca burada 5-60 dk suruklenme yakalanabilir",
        f"  kapanis sonrasi (>=16:00 ET): {distribution['kapanis_sonrasi']:>6,}  %{pct('kapanis_sonrasi'):.1f}",
    ]
    if distribution["zamansiz"]:
        lines.append(f"  zaman damgasi yok           : {distribution['zamansiz']:>6,}")
    lines += [
        "─" * 66,
        f"  Haberlerin %{distribution['piyasa_kapali_oran'] * 100:.1f}'i PIYASA KAPALIYKEN yayinlaniyor.",
        "  Bu olaylarda fiyat, siz islem yapamadan bosluk yapar; 'ikinci dalga'",
        "  tezi bu kisim icin YAPISAL OLARAK uygulanamaz.",
    ]
    return "\n".join(lines)


def et_session_date(stamp):  # noqa: ANN001
    """Kabul damgasinin ET takvim gunu. Saat dilimsiz damga UTC kabul edilir."""
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)).astimezone(_ET).date()


def group_after_close_filings(
    by_date,  # noqa: ANN001 — dict[date, list[Filing]]
    filter_fn=None,  # noqa: ANN001
    after_hours_from_et_hour: int = 15,
) -> dict[date, list]:
    """Kapanis sonrasi dosyalamalari ET KABUL GUNUNE gore gruplar.

    Olay gunu T = kabulun ET takvim gunu (`Filing.filing_date` DEGIL):
    EDGAR, 17:30 ET sonrasi kabulleri SONRAKI is gunune tarihler; kis
    20:00 ET (= ertesi gun 01:00Z) bir kabul filingDate'te Jan-11 olur
    ama gercek gece boslugu Jan-10 kapanis -> Jan-11 acilistir. Cuma
    aksami kabul, filingDate'te Pazartesi'dir. Grup, ET gunundeki en gec
    dosyalama `after_hours_from_et_hour`'a ulasiyorsa tutulur. Zaman
    damgasiz dosyalamalar yalniz ayni `filing_date`'li bir zamanli grupa
    katilir (kendi basina olay kurmaz).
    """
    timed: dict[date, list] = {}
    untimed: list = []
    for filings in by_date.values():
        for f in filings:
            if filter_fn is not None and not filter_fn(f):
                continue
            if f.acceptance_datetime:
                timed.setdefault(et_session_date(f.acceptance_datetime), []).append(f)
            else:
                untimed.append(f)
    for f in untimed:
        if f.filing_date in timed:
            timed[f.filing_date].append(f)
    def latest_et_hour(group: list) -> int:
        return max(
            (f.acceptance_datetime if f.acceptance_datetime.tzinfo
             else f.acceptance_datetime.replace(tzinfo=UTC)).astimezone(_ET).hour
            for f in group
            if f.acceptance_datetime
        )

    return {
        anchor: group
        for anchor, group in timed.items()
        if latest_et_hour(group) >= after_hours_from_et_hour
    }


def build_gap_events(
    calendar,  # noqa: ANN001 — EventCalendar
    data: dict[str, pd.DataFrame],
    after_hours_from_et_hour: int = 15,
    filter_fn=None,  # noqa: ANN001
    volume_lookback: int = 20,
    after_hours_from_utc_hour: int | None = None,
) -> list[GapEvent]:
    """Kapanis sonrasi dosyalamalari bosluk olaylarina cevirir.

    Args:
        after_hours_from_et_hour: ET yerel saati; bu saatten SONRAKI
            dosyalamalar "kapanis sonrasi" sayilir (15:00 ET, kapanistan
            1 saat once — muhafazakar sinir). Yaz ve kis saatinde ayni.
        after_hours_from_utc_hour: ESKI parametre (geriye uyumluluk).
            Verilirse yaz-esdegeri ET saatine cevrilir (UTC - 4), kisin
            UTC'ye sabitlenmez. `intraday_gap` ile ayni kural.

    Yalnizca kapanis sonrasi dosyalamalar alinir; seans icinde yapilan
    bir dosyalama farkli bir olgudur ve ayni kovaya konmamalidir.
    """
    if after_hours_from_utc_hour is not None:
        after_hours_from_et_hour = after_hours_from_utc_hour - 4
    events: list[GapEvent] = []

    for ticker, frame in data.items():
        by_date = calendar.by_ticker.get(ticker)
        if not by_date or frame is None or len(frame) < 30:
            continue

        days = pd.to_datetime(frame["ts"], utc=True).dt.date.tolist()
        idx_of = {d: i for i, d in enumerate(days)}
        opens = frame["open"].to_numpy()
        closes = frame["close"].to_numpy()
        volumes = frame["volume"].to_numpy()
        vol_ma = pd.Series(volumes).rolling(volume_lookback, min_periods=5).mean().to_numpy()

        # Olay gunu = kabulun ET takvim gunu. O gunun gunluk mumu yoksa
        # (hafta sonu/tatil) olay ATLANIR — tahmin edilmez.
        for anchor_date, selected in group_after_close_filings(
            by_date, filter_fn, after_hours_from_et_hour
        ).items():
            i = idx_of.get(anchor_date)
            if i is None or i + 5 >= len(closes):
                continue

            close_t = closes[i]
            open_next, close_next = opens[i + 1], closes[i + 1]
            if close_t <= 0 or open_next <= 0:
                continue

            vol_ratio = 1.0
            if i + 1 < len(vol_ma) and vol_ma[i + 1] and vol_ma[i + 1] > 0:
                vol_ratio = float(volumes[i + 1] / vol_ma[i + 1])

            events.append(
                GapEvent(
                    ticker=ticker,
                    filing_date=anchor_date,
                    next_session=days[i + 1],
                    gap_pct=float(open_next / close_t - 1),
                    intraday_pct=float(close_next / open_next - 1),
                    day2_pct=float(closes[i + 2] / close_next - 1),
                    day5_pct=float(closes[i + 5] / close_next - 1),
                    volume_ratio=vol_ratio,
                    item_codes=tuple(c for f in selected for c in f.item_codes),
                    is_earnings=any(f.is_earnings for f in selected),
                )
            )

    return events


def build_placebo_gaps(
    data: dict[str, pd.DataFrame],
    n_per_symbol: int = 40,
    volume_lookback: int = 20,
    seed: int = 23,
) -> list[GapEvent]:
    """PLASEBO — olay OLMAYAN gunlerin bosluklari.

    Zorunlu kontrol: bu evren survivorship bias tasidigi icin, herhangi
    bir bosluk sonrasi da pozitif devam gorunebilir. Olay etkisi ancak
    bu tabandan arta kalan kisimdir.
    """
    rng = np.random.default_rng(seed)
    events: list[GapEvent] = []

    for ticker, frame in data.items():
        if frame is None or len(frame) < 60:
            continue
        days = pd.to_datetime(frame["ts"], utc=True).dt.date.tolist()
        opens = frame["open"].to_numpy()
        closes = frame["close"].to_numpy()
        volumes = frame["volume"].to_numpy()
        vol_ma = pd.Series(volumes).rolling(volume_lookback, min_periods=5).mean().to_numpy()

        low, high = volume_lookback, len(closes) - 6
        if high <= low:
            continue

        # Tekrarsiz gun secimi: ayni gun birden cok kez cekilirse n ve t sismez.
        for i in rng.choice(np.arange(low, high), size=min(n_per_symbol, high - low), replace=False):
            i = int(i)
            close_t, open_next, close_next = closes[i], opens[i + 1], closes[i + 1]
            if close_t <= 0 or open_next <= 0:
                continue
            vol_ratio = 1.0
            if i + 1 < len(vol_ma) and vol_ma[i + 1] and vol_ma[i + 1] > 0:
                vol_ratio = float(volumes[i + 1] / vol_ma[i + 1])
            events.append(
                GapEvent(
                    ticker=ticker,
                    filing_date=days[i],
                    next_session=days[i + 1],
                    gap_pct=float(open_next / close_t - 1),
                    intraday_pct=float(close_next / open_next - 1),
                    day2_pct=float(closes[i + 2] / close_next - 1),
                    day5_pct=float(closes[i + 5] / close_next - 1),
                    volume_ratio=vol_ratio,
                )
            )
    return events


def filter_events(
    events: list[GapEvent],
    min_abs_gap: float = 0.0,
    min_volume_ratio: float = 0.0,
    gap_direction: int | None = None,
    earnings_only: bool | None = None,
) -> list[GapEvent]:
    """Olay kumesini daraltir."""
    out = events
    if min_abs_gap > 0:
        out = [e for e in out if abs(e.gap_pct) >= min_abs_gap]
    if min_volume_ratio > 0:
        out = [e for e in out if e.volume_ratio >= min_volume_ratio]
    if gap_direction is not None:
        out = [e for e in out if e.gap_direction == gap_direction]
    if earnings_only is not None:
        out = [e for e in out if e.is_earnings == earnings_only]
    return out


def compare(event_result: GapStudyResult, placebo_result: GapStudyResult, horizon: str = "intraday") -> str:
    """Olay etkisini plasebodan arindirilmis olarak raporlar."""
    e = event_result.continuation(horizon)
    p = placebo_result.continuation(horizon)
    net = e["mean"] - p["mean"]

    se_e = abs(e["mean"] / e["t"]) if e["t"] else 0.0
    se_p = abs(p["mean"] / p["t"]) if p["t"] else 0.0
    se = (se_e**2 + se_p**2) ** 0.5
    t = net / se if se > 0 else 0.0

    # Yon ONEMLI: plasebodan DUSUK bir devam, islenebilir bir bulgu
    # degildir — tam tersi, piyasanin haberi acilista daha eksiksiz
    # fiyatladigini gosterir. "Anlamli" ile "islenebilir" ayni sey degil.
    if abs(t) <= 2.0:
        verdict = "anlamsiz"
    elif net > 0:
        verdict = "ISLENEBILIR OLAY ETKISI"
    else:
        verdict = "TERS ETKI (olay boslugu plasebodan AZ devam ediyor)"
    return (
        f"  olay    %{e['mean'] * 100:+.3f} (t={e['t']:+.2f}, n={e['n']:,})  |  "
        f"plasebo %{p['mean'] * 100:+.3f} (n={p['n']:,})  |  "
        f"FARK %{net * 100:+.3f} t={t:+.2f} -> {verdict}"
    )
