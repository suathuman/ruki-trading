"""Zaman disiplini (planda acik nokta 4 — spesifikasyonda hic yoktu).

Uc ayri saat dilimi var ve karistirilmasi sessiz felakettir:
  - sunucu / DB / is mantigi : UTC
  - borsa (seans, tatil)     : America/New_York
  - kullanici raporu         : Europe/Zurich

KURAL: is mantiginda dolasan her datetime tz-aware UTC'dir. Yerel saat
yalnizca (a) seans hesaplarinin icinde, (b) rapor formatlamada gorunur.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc
MARKET_TZ = ZoneInfo("America/New_York")
DISPLAY_TZ = ZoneInfo("Europe/Zurich")


def now_utc() -> datetime:
    return datetime.now(UTC)


def ensure_utc(dt: datetime) -> datetime:
    """Naive datetime'i reddeder, aware olani UTC'ye cevirir.

    Naive datetime'i "herhalde UTC'dir" diye kabul etmek, yaz saati
    gecislerinde bir saatlik sessiz kaymanin en yaygin sebebidir.
    """
    if dt.tzinfo is None:
        raise ValueError(f"naive datetime yasak: {dt!r} — tz-aware UTC bekleniyor")
    return dt.astimezone(UTC)


def to_market(dt: datetime) -> datetime:
    return ensure_utc(dt).astimezone(MARKET_TZ)


def to_display(dt: datetime) -> datetime:
    return ensure_utc(dt).astimezone(DISPLAY_TZ)


def fmt_display(dt: datetime) -> str:
    return to_display(dt).strftime("%Y-%m-%d %H:%M %Z")


def floor_to_timeframe(dt: datetime, timeframe: str) -> datetime:
    """Zaman damgasini mum acilisina yuvarlar (asagi).

    Gunluk mumlar borsa gunune gore yuvarlanir (ET), dakikalik/saatlik
    mumlar UTC duvar saatine gore.
    """
    dt = ensure_utc(dt)
    minutes = timeframe_minutes(timeframe)
    if timeframe == "1d":
        market = dt.astimezone(MARKET_TZ)
        return market.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
    epoch_minutes = int(dt.timestamp() // 60)
    return datetime.fromtimestamp((epoch_minutes - epoch_minutes % minutes) * 60, tz=UTC)


_TIMEFRAME_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 1440}


def timeframe_minutes(timeframe: str) -> int:
    if timeframe not in _TIMEFRAME_MINUTES:
        raise ValueError(f"bilinmeyen timeframe {timeframe!r}; izinliler: {list(_TIMEFRAME_MINUTES)}")
    return _TIMEFRAME_MINUTES[timeframe]


def timeframe_delta(timeframe: str) -> timedelta:
    return timedelta(minutes=timeframe_minutes(timeframe))


def is_stale(ts: datetime, max_age_seconds: float, reference: datetime | None = None) -> bool:
    """Bolum 7.6 / 11.4: bayat veriyle islem yapilmaz."""
    ref = ensure_utc(reference) if reference else now_utc()
    return (ref - ensure_utc(ts)).total_seconds() > max_age_seconds
