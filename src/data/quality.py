"""Veri kalitesi kontrolleri (Bolum 7.6).

Felsefe: kotu veriyle uretilen sinyal, sinyal degil gurultudur. Bu modul
"suphe varsa islem yok" der; asla "muhtemelen iyidir" demez.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

import pandas as pd

from src.utils.timeutils import ensure_utc, is_stale, timeframe_delta


class QualityIssue(str):
    pass


STALE = "stale_data"
PRICE_OUTLIER = "price_outlier"
CANDLE_GAP = "candle_gap"
BAD_OHLC = "bad_ohlc"
NON_POSITIVE_PRICE = "non_positive_price"
DUPLICATE_TIMESTAMP = "duplicate_timestamp"
UNSORTED = "unsorted_timestamps"
FEED_HEARTBEAT_LOST = "feed_heartbeat_lost"
ZERO_VOLUME = "zero_volume"


@dataclass(frozen=True)
class QualityReport:
    """Bir veri parcasinin kullanilabilirlik karari."""

    ticker: str
    timeframe: str
    issues: list[str] = field(default_factory=list)
    details: dict = field(default_factory=dict)

    @property
    def is_tradable(self) -> bool:
        """Bu veriyle islem acilabilir mi?

        Hacim sifiri tek basina islemi engellemez (kimi mumlarda dogal),
        gerisi engeller.
        """
        blocking = set(self.issues) - {ZERO_VOLUME}
        return not blocking

    @property
    def is_usable_for_indicators(self) -> bool:
        """Gosterge hesabi icin yeterli mi? Mum bosluguna tolerans yok."""
        return not ({CANDLE_GAP, BAD_OHLC, DUPLICATE_TIMESTAMP, UNSORTED} & set(self.issues))

    def __str__(self) -> str:
        if not self.issues:
            return f"{self.ticker}/{self.timeframe}: temiz"
        return f"{self.ticker}/{self.timeframe}: {', '.join(self.issues)}"


def check_tick(
    ticker: str,
    ts: datetime,
    price: float,
    previous_close: float | None,
    max_staleness_seconds: float,
    max_deviation_pct: float,
    reference: datetime | None = None,
) -> QualityReport:
    """Tek bir fiyat noktasinin kontrolu (Bolum 7.6).

    Args:
        ts: tick'in zaman damgasi (tz-aware).
        previous_close: onceki kapanis; None ise sapma kontrolu atlanir.
        max_deviation_pct: 0.30 = %30 sapma suphelidir.
    """
    issues: list[str] = []
    details: dict = {}

    if price <= 0:
        issues.append(NON_POSITIVE_PRICE)
        details["price"] = price

    if is_stale(ts, max_staleness_seconds, reference):
        issues.append(STALE)
        ref = ensure_utc(reference) if reference else None
        details["age_seconds"] = (
            (ref - ensure_utc(ts)).total_seconds() if ref else "reference=now"
        )

    if previous_close and previous_close > 0 and price > 0:
        deviation = abs(price - previous_close) / previous_close
        if deviation > max_deviation_pct:
            issues.append(PRICE_OUTLIER)
            details["deviation_pct"] = round(deviation, 4)

    return QualityReport(ticker=ticker, timeframe="tick", issues=issues, details=details)


def check_candles(
    df: pd.DataFrame,
    ticker: str,
    timeframe: str,
    expect_continuous: bool = False,
    max_deviation_pct: float = 0.30,
) -> QualityReport:
    """Mum serisinin butunluk kontrolu.

    Args:
        df: `ts, open, high, low, close, volume` sutunlu, ts tz-aware UTC.
        expect_continuous: True ise seans bosluklari da bosluk sayilir.
            Gunluk/gun-ici serilerde borsa tatilleri dogal bosluk oldugu
            icin varsayilan False; surekli akista True verilir.
    """
    issues: list[str] = []
    details: dict = {}

    required = {"ts", "open", "high", "low", "close", "volume"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"eksik sutunlar: {sorted(missing)}")

    if df.empty:
        return QualityReport(ticker, timeframe, [CANDLE_GAP], {"reason": "bos seri"})

    ts = pd.to_datetime(df["ts"], utc=True)

    if not ts.is_monotonic_increasing:
        issues.append(UNSORTED)
    if ts.duplicated().any():
        issues.append(DUPLICATE_TIMESTAMP)
        details["duplicates"] = int(ts.duplicated().sum())

    bad_ohlc = (
        (df["high"] < df["low"])
        | (df["high"] < df["open"])
        | (df["high"] < df["close"])
        | (df["low"] > df["open"])
        | (df["low"] > df["close"])
    )
    if bad_ohlc.any():
        issues.append(BAD_OHLC)
        details["bad_ohlc_rows"] = int(bad_ohlc.sum())

    if (df[["open", "high", "low", "close"]] <= 0).any().any():
        issues.append(NON_POSITIVE_PRICE)

    if (df["volume"] == 0).any():
        details["zero_volume_bars"] = int((df["volume"] == 0).sum())
        issues.append(ZERO_VOLUME)

    # Mum bosluklari: ardisik mumlar arasindaki fark beklenen periyodun
    # 1.5 katini asiyorsa bosluk. Gosterge hesabi bu durumda gecersizdir.
    if expect_continuous and len(ts) > 1:
        expected = timeframe_delta(timeframe)
        deltas = ts.diff().dropna()
        gaps = deltas[deltas > expected * 1.5]
        if not gaps.empty:
            issues.append(CANDLE_GAP)
            details["gap_count"] = int(len(gaps))
            details["largest_gap"] = str(gaps.max())

    # Mumdan muma asiri sicrama (split duzeltmesi kacmis olabilir).
    closes = df["close"].astype(float)
    if len(closes) > 1:
        jumps = (closes.pct_change().abs() > max_deviation_pct).fillna(False)
        if jumps.any():
            issues.append(PRICE_OUTLIER)
            details["outlier_bars"] = int(jumps.sum())
            details["max_jump_pct"] = round(float(closes.pct_change().abs().max()), 4)

    return QualityReport(ticker, timeframe, issues, details)


@dataclass
class FeedHeartbeat:
    """Besleme nabzi (Bolum 7.6: 'feed heartbeat kesildi mi -> acil moda gec').

    Bu nesne tek basina bir kill switch tetikleyicisidir; bu yuzden
    'kac saniyedir sessiz' sorusunun cevabi her zaman olculebilir olmali.
    """

    name: str
    max_silence_seconds: float
    last_message_at: datetime | None = None

    def beat(self, ts: datetime | None = None) -> None:
        from src.utils.timeutils import now_utc

        self.last_message_at = ensure_utc(ts) if ts else now_utc()

    def is_alive(self, reference: datetime | None = None) -> bool:
        if self.last_message_at is None:
            return False
        return not is_stale(self.last_message_at, self.max_silence_seconds, reference)

    def silence_seconds(self, reference: datetime | None = None) -> float:
        from src.utils.timeutils import now_utc

        if self.last_message_at is None:
            return float("inf")
        ref = ensure_utc(reference) if reference else now_utc()
        return (ref - self.last_message_at).total_seconds()
