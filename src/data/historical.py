"""Tarihsel veri toplama — cok kaynakli (Bolum 5, 7.2).

Kaynak onceligi:
  1. Alpaca SIP  — anahtar varsa. TAM piyasa verisi, backtest icin dogru
     olan bu. Ucretsiz katmanda `end >= simdi - 15dk` sarti var; bu kural
     kodda ZORLANIR, cunku ihlali sessizce bos yanit dondurur.
  2. yfinance    — anahtarsiz. Bugun calisan yol; gunluk/gun-ici mumlar.

Bolum 7.3 hatirlatmasi: canli sinyal IEX ornekleminden, backtest SIP'ten
gelir. Bu sapma bilerek kabul edildi ve shadow mode'da olculur.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import pandas as pd

from src.utils.timeutils import UTC, ensure_utc, now_utc

log = logging.getLogger(__name__)

# Ucretsiz SIP kurali: `end` en az bu kadar eski olmali (Bolum 7.2).
SIP_FREE_DELAY = timedelta(minutes=15)
_SAFETY_MARGIN = timedelta(minutes=1)

CANDLE_COLUMNS = ["ts", "open", "high", "low", "close", "volume"]

_YF_INTERVAL = {"1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m", "1h": "1h", "1d": "1d"}
_ALPACA_TIMEFRAME = {"1m": "1Min", "5m": "5Min", "15m": "15Min", "1h": "1Hour", "1d": "1Day"}


class DataSourceError(RuntimeError):
    pass


@dataclass(frozen=True)
class FetchResult:
    ticker: str
    timeframe: str
    source: str
    frame: pd.DataFrame

    @property
    def rows(self) -> int:
        return len(self.frame)


def clamp_end_for_free_sip(end: datetime, reference: datetime | None = None) -> datetime:
    """`end`i ucretsiz SIP penceresine cekmek (Bolum 7.2).

    Alpaca'nin ucretsiz katmaninda `end` 15 dakikadan yeniyse SIP verisi
    dondurulmez. Bunu cagiranin hatirlamasina birakmak yerine burada
    zorluyoruz; 1 dakikalik ek pay saat kaymalarina karsi.
    """
    ref = ensure_utc(reference) if reference else now_utc()
    latest_allowed = ref - SIP_FREE_DELAY - _SAFETY_MARGIN
    return min(ensure_utc(end), latest_allowed)


def _empty_frame() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype="float64") for c in CANDLE_COLUMNS}).astype(
        {"ts": "datetime64[ns, UTC]"}
    )


def _normalise(df: pd.DataFrame, ticker: str) -> pd.DataFrame:
    """Kaynak ne olursa olsun ayni sema: ts(UTC), ohlcv, artan sirali, tekil."""
    if df is None or df.empty:
        return _empty_frame()
    out = df.copy()
    out.columns = [str(c).lower() for c in out.columns]
    rename = {"datetime": "ts", "date": "ts", "timestamp": "ts", "index": "ts"}
    out = out.rename(columns={k: v for k, v in rename.items() if k in out.columns})
    if "ts" not in out.columns:
        out = out.reset_index().rename(columns={out.index.name or "index": "ts"})
        out.columns = [str(c).lower() for c in out.columns]
        if "ts" not in out.columns:
            for cand in ("date", "datetime", "timestamp"):
                if cand in out.columns:
                    out = out.rename(columns={cand: "ts"})
                    break
    missing = set(CANDLE_COLUMNS) - set(out.columns)
    if missing:
        raise DataSourceError(f"{ticker}: normalize sonrasi eksik sutun {sorted(missing)}")

    out = out[CANDLE_COLUMNS]
    ts = pd.to_datetime(out["ts"], utc=True)
    out = out.assign(ts=ts).dropna(subset=CANDLE_COLUMNS)
    out = out.drop_duplicates(subset="ts", keep="last").sort_values("ts").reset_index(drop=True)
    for col in ("open", "high", "low", "close", "volume"):
        out[col] = pd.to_numeric(out[col], errors="coerce")
    return out.dropna().reset_index(drop=True)


# --------------------------------------------------------------------------
# yfinance — anahtarsiz yol
# --------------------------------------------------------------------------


def fetch_yfinance(
    ticker: str, timeframe: str, start: datetime, end: datetime,
    prepost: bool = False,
) -> pd.DataFrame:
    """yfinance'ten mum cek. Split/temettu duzeltmesi uygulanmis fiyat.

    `auto_adjust=True`: Bolum 7.5'te backtest icin sart kosulan fiyat
    duzeltmesi. Duzeltilmemis seride her split yapay bir %50 dususe
    benzer ve stratejiyi yaniltir.

    `prepost`: seans oncesi ve sonrasi mumlari da getirir.

      NEDEN GEREKLI: Capital.com bu hisselerde 08:00-00:00 UTC islem
      sunuyor (olculdu, 2026-09-11), sistem ise NYSE takvimiyle
      13:30-20:00 kullaniyor — mevcut pencerenin %41'i.

      ABD uzatilmis seansi TAM OLARAK o araligi dolduruyor:
          seans oncesi : 04:00-09:30 ET = 08:00-13:30 UTC
          seans sonrasi: 16:00-20:00 ET = 20:00-00:00 UTC

      Yani brokerin sundugu pencere ile yfinance'in verebildigi
      uzatilmis seans birebir ortusuyor.

      DIKKAT: uzatilmis seansta hacim dusuk, spread genistir. Bu veri
      "daha fazla mum" degil FARKLI BIR REJIM'dir ve ayri olculmelidir
      — bu yuzden ayri bir timeframe etiketiyle saklanir.
    """
    import yfinance as yf

    if timeframe not in _YF_INTERVAL:
        raise ValueError(f"yfinance {timeframe!r} desteklemiyor")

    raw = yf.download(
        tickers=ticker,
        start=ensure_utc(start).date(),
        end=(ensure_utc(end) + timedelta(days=1)).date(),
        interval=_YF_INTERVAL[timeframe],
        auto_adjust=True,
        actions=False,
        progress=False,
        threads=False,
        prepost=prepost,
    )
    if raw is None or raw.empty:
        return _empty_frame()
    if isinstance(raw.columns, pd.MultiIndex):
        raw.columns = raw.columns.get_level_values(0)
    raw = raw.reset_index()
    raw.columns = [str(c).lower() for c in raw.columns]
    if "adj close" in raw.columns and "close" not in raw.columns:
        raw = raw.rename(columns={"adj close": "close"})
    frame = _normalise(raw, ticker)
    # Gunluk mumlarda yfinance tarihi gece yarisi UTC olarak verir; mum
    # acilis zamani olarak kabul ediyoruz (semadaki sozlesme bu).
    return frame[(frame["ts"] >= ensure_utc(start)) & (frame["ts"] <= ensure_utc(end))].reset_index(
        drop=True
    )


# --------------------------------------------------------------------------
# Alpaca — anahtar gelince
# --------------------------------------------------------------------------


def alpaca_credentials(env: dict[str, str] | None = None) -> tuple[str, str] | None:
    e = os.environ if env is None else env
    key, secret = e.get("ALPACA_API_KEY"), e.get("ALPACA_API_SECRET")
    if key and secret:
        return key, secret
    return None


def fetch_alpaca(
    ticker: str,
    timeframe: str,
    start: datetime,
    end: datetime,
    feed: str = "sip",
    session=None,  # noqa: ANN001
    env: dict[str, str] | None = None,
) -> pd.DataFrame:
    """Alpaca historical bars. Ucretsiz SIP kurali burada zorlanir."""
    import requests

    creds = alpaca_credentials(env)
    if creds is None:
        raise DataSourceError("ALPACA_API_KEY / ALPACA_API_SECRET tanimli degil")
    if timeframe not in _ALPACA_TIMEFRAME:
        raise ValueError(f"alpaca {timeframe!r} desteklemiyor")

    safe_end = clamp_end_for_free_sip(end) if feed == "sip" else ensure_utc(end)
    if safe_end <= ensure_utc(start):
        log.warning("%s: ucretsiz SIP penceresi bos (start=%s end=%s)", ticker, start, safe_end)
        return _empty_frame()

    key, secret = creds
    http = session or requests.Session()
    url = "https://data.alpaca.markets/v2/stocks/bars"
    params = {
        "symbols": ticker,
        "timeframe": _ALPACA_TIMEFRAME[timeframe],
        "start": ensure_utc(start).isoformat().replace("+00:00", "Z"),
        "end": safe_end.isoformat().replace("+00:00", "Z"),
        "limit": 10000,
        "adjustment": "all",
        "feed": feed,
    }
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}

    rows: list[dict] = []
    page_token: str | None = None
    while True:
        if page_token:
            params["page_token"] = page_token
        resp = http.get(url, params=params, headers=headers, timeout=30)
        if resp.status_code != 200:
            raise DataSourceError(f"alpaca {resp.status_code}: {resp.text[:200]}")
        payload = resp.json()
        rows.extend(payload.get("bars", {}).get(ticker, []) or [])
        page_token = payload.get("next_page_token")
        if not page_token:
            break

    if not rows:
        return _empty_frame()
    df = pd.DataFrame(rows).rename(
        columns={"t": "ts", "o": "open", "h": "high", "l": "low", "c": "close", "v": "volume"}
    )
    return _normalise(df, ticker)


# --------------------------------------------------------------------------
# Ust seviye
# --------------------------------------------------------------------------


def fetch_candles(
    ticker: str,
    timeframe: str,
    start: datetime,
    end: datetime,
    prefer: str = "auto",
    env: dict[str, str] | None = None,
    prepost: bool = False,
) -> FetchResult:
    """Mum cek; kaynagi otomatik sec, birincil basarisiz olursa yedege dus.

    Args:
        prefer: "auto" (anahtar varsa Alpaca), "yfinance" veya "alpaca".

    Bolum 20.4: tek kaynaga bagli sistem, o kaynak sacmaladiginda koru
    korune islem acar. Bu yuzden yedek yol her zaman mevcut.
    """
    order: list[str]
    if prefer == "yfinance":
        order = ["yfinance"]
    elif prefer == "alpaca":
        order = ["alpaca"]
    else:
        order = ["alpaca", "yfinance"] if alpaca_credentials(env) else ["yfinance"]

    if prepost and "alpaca" in order:
        # Alpaca yolunda uzatilmis seans ayri bir feed parametresi
        # ister ve ucretsiz SIP kurallarina takilir. Karisik kaynakli
        # bir seri, yarisi uzatilmis yarisi degil bir seri olurdu —
        # olculen sey veri degil kaynak farki olur.
        order = ["yfinance"]

    errors: list[str] = []
    for source in order:
        try:
            if source == "alpaca":
                frame = fetch_alpaca(ticker, timeframe, start, end, env=env)
            else:
                frame = fetch_yfinance(ticker, timeframe, start, end, prepost=prepost)
            if not frame.empty:
                return FetchResult(ticker, timeframe, source, frame)
            errors.append(f"{source}: bos yanit")
        except Exception as exc:  # noqa: BLE001 — kaynak hatasi yedege dusmeyi engellemez
            errors.append(f"{source}: {exc}")
            log.warning("%s icin %s basarisiz: %s", ticker, source, exc)

    log.warning("%s/%s icin veri bulunamadi (%s)", ticker, timeframe, "; ".join(errors))
    return FetchResult(ticker, timeframe, order[-1], _empty_frame())


def store_candles(session, result: FetchResult) -> int:  # noqa: ANN001
    """Mumlari DB'ye yaz; (ticker, timeframe, ts) uzerinde upsert.

    Returns:
        Yazilan (eklenen veya guncellenen) satir sayisi.
    """
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from src.db.models import Candle

    if result.frame.empty:
        return 0

    records = [
        {
            "ticker": result.ticker,
            "timeframe": result.timeframe,
            "ts": row.ts.to_pydatetime(),
            "open": float(row.open),
            "high": float(row.high),
            "low": float(row.low),
            "close": float(row.close),
            "volume": float(row.volume),
            "source": result.source,
        }
        for row in result.frame.itertuples(index=False)
    ]

    dialect = session.bind.dialect.name
    if dialect == "postgresql":
        stmt = pg_insert(Candle).values(records)
        stmt = stmt.on_conflict_do_update(
            index_elements=["ticker", "timeframe", "ts"],
            set_={
                "open": stmt.excluded.open,
                "high": stmt.excluded.high,
                "low": stmt.excluded.low,
                "close": stmt.excluded.close,
                "volume": stmt.excluded.volume,
                "source": stmt.excluded.source,
            },
        )
        session.execute(stmt)
    else:
        for rec in records:
            existing = (
                session.query(Candle)
                .filter_by(ticker=rec["ticker"], timeframe=rec["timeframe"], ts=rec["ts"])
                .one_or_none()
            )
            if existing:
                for k, v in rec.items():
                    setattr(existing, k, v)
            else:
                session.add(Candle(**rec))
    return len(records)


def load_candles(
    session,  # noqa: ANN001
    ticker: str,
    timeframe: str,
    start: datetime | date | None = None,
    end: datetime | date | None = None,
) -> pd.DataFrame:
    """DB'den mum serisi oku; strateji/backtest'in tek okuma yolu."""
    from src.db.models import Candle

    q = session.query(Candle).filter(Candle.ticker == ticker, Candle.timeframe == timeframe)
    if start is not None:
        q = q.filter(Candle.ts >= _as_dt(start))
    if end is not None:
        q = q.filter(Candle.ts <= _as_dt(end))
    rows = q.order_by(Candle.ts).all()
    if not rows:
        return _empty_frame()
    return pd.DataFrame(
        {
            "ts": pd.to_datetime([r.ts for r in rows], utc=True),
            "open": [r.open for r in rows],
            "high": [r.high for r in rows],
            "low": [r.low for r in rows],
            "close": [r.close for r in rows],
            "volume": [r.volume for r in rows],
        }
    )


def _as_dt(value: datetime | date) -> datetime:
    if isinstance(value, datetime):
        return ensure_utc(value)
    return datetime(value.year, value.month, value.day, tzinfo=UTC)
