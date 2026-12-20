"""Teknik gostergeler (Bolum 8.1) — look-ahead disipliniyle.

EN KRITIK KURAL (Bolum 15.2): karar aninda, KAPANMAMIS mumun kapanisi
bilinemez. Bu yuzden her gosterge iki bicimde sunulur:

  compute_*(df)          ham gosterge serisi (mum kapanisinda gecerli)
  decision_frame(df)     KARAR aninda bilinebilir degerler — hepsi shift(1)

Backtest `decision_frame` kullanir. Bu bir konvansiyon degil, testle
zorlanan bir sozlesmedir (tests/test_no_lookahead.py): son mumun degeri
degistirildiginde karar cerçevesinin son satiri DEGISMEMELIDIR.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

OHLCV = ("open", "high", "low", "close", "volume")


def _require(df: pd.DataFrame, cols: tuple[str, ...] = OHLCV) -> None:
    missing = set(cols) - set(df.columns)
    if missing:
        raise ValueError(f"eksik sutunlar: {sorted(missing)}")


def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False, min_periods=period).mean()


def sma(series: pd.Series, period: int) -> pd.Series:
    return series.rolling(period, min_periods=period).mean()


def rsi(series: pd.Series, period: int = 14) -> pd.Series:
    """Wilder RSI."""
    delta = series.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    out = 100 - (100 / (1 + rs))
    # Kayipsiz seride RSI 100'dur; NaN degil.
    return out.where(avg_loss != 0, 100.0).where(avg_gain != 0, out.where(avg_gain != 0, 0.0))


def true_range(df: pd.DataFrame) -> pd.Series:
    _require(df, ("high", "low", "close"))
    prev_close = df["close"].shift(1)
    return pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Wilder ATR. Pozisyon boyutunun temeli (Bolum 11.1)."""
    return true_range(df).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def atr_percentile(df: pd.DataFrame, period: int = 14, lookback: int = 252) -> pd.Series:
    """ATR'nin kendi gecmisindeki yuzdeligi (Bolum 8.3 yuksek-vol rejimi).

    Mutlak ATR sembollerarasi karsilastirilamaz; yuzdelik karsilastirilir.
    """
    a = atr(df, period)
    return a.rolling(lookback, min_periods=max(20, period)).rank(pct=True)


def vwap(df: pd.DataFrame, session_reset: pd.Series | None = None) -> pd.Series:
    """Hacim agirlikli ortalama fiyat.

    Args:
        session_reset: True olan satirlarda birikim sifirlanir (seans
            basi). Verilmezse seri boyunca kumulatif.
    """
    _require(df)
    typical = (df["high"] + df["low"] + df["close"]) / 3
    pv = typical * df["volume"]
    if session_reset is None:
        return pv.cumsum() / df["volume"].cumsum().replace(0.0, np.nan)
    group = session_reset.cumsum()
    return pv.groupby(group).cumsum() / df["volume"].groupby(group).cumsum().replace(0.0, np.nan)


def bollinger(series: pd.Series, period: int = 20, num_std: float = 2.0) -> pd.DataFrame:
    mid = sma(series, period)
    std = series.rolling(period, min_periods=period).std(ddof=0)
    return pd.DataFrame(
        {
            "bb_mid": mid,
            "bb_upper": mid + num_std * std,
            "bb_lower": mid - num_std * std,
            "bb_width": (2 * num_std * std) / mid.replace(0.0, np.nan),
        }
    )


def adx(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """Wilder ADX + yonlu gostergeler. Rejim tespitinin omurgasi."""
    _require(df, ("high", "low", "close"))
    up = df["high"].diff()
    down = -df["low"].diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=df.index)

    alpha = 1 / period
    tr_s = true_range(df).ewm(alpha=alpha, adjust=False, min_periods=period).mean()
    plus_di = 100 * plus_dm.ewm(alpha=alpha, adjust=False, min_periods=period).mean() / tr_s.replace(0.0, np.nan)
    minus_di = 100 * minus_dm.ewm(alpha=alpha, adjust=False, min_periods=period).mean() / tr_s.replace(0.0, np.nan)
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, np.nan)
    return pd.DataFrame(
        {
            "adx": dx.ewm(alpha=alpha, adjust=False, min_periods=period).mean(),
            "plus_di": plus_di,
            "minus_di": minus_di,
        }
    )


def obv(df: pd.DataFrame) -> pd.Series:
    _require(df, ("close", "volume"))
    direction = np.sign(df["close"].diff().fillna(0.0))
    return (direction * df["volume"]).cumsum()


def relative_volume(df: pd.DataFrame, lookback: int = 20) -> pd.Series:
    """Hacmin kendi ortalamasina orani (Bolum 7.3 kural 2).

    'Hacim mutlak degil, goreli kullanilir': IEX ornekleme hatasi oranda
    birbirini goturur, mutlak lot sayisinda gotürmez.
    """
    _require(df, ("volume",))
    avg = df["volume"].rolling(lookback, min_periods=max(5, lookback // 2)).mean()
    return df["volume"] / avg.replace(0.0, np.nan)


def donchian(df: pd.DataFrame, period: int = 20) -> pd.DataFrame:
    """Donchian kanali — trend_breakout stratejisinin temeli.

    ONEMLI: kanal siniri, MEVCUT mumu HARIC tutarak hesaplanir. Aksi
    halde "bugunku tepe bugun kirildi" gibi tanimi geregi hep dogru olan
    bir kosul olusur ve backtest yalan soyler.
    """
    _require(df, ("high", "low"))
    return pd.DataFrame(
        {
            "dc_upper": df["high"].shift(1).rolling(period, min_periods=period).max(),
            "dc_lower": df["low"].shift(1).rolling(period, min_periods=period).min(),
        }
    )


def compute_all(df: pd.DataFrame) -> pd.DataFrame:
    """Tum gostergeleri hesaplar (mum kapanisinda gecerli degerler)."""
    _require(df)
    close = df["close"]
    out = pd.DataFrame(index=df.index)
    for p in (9, 21, 50, 200):
        out[f"ema_{p}"] = ema(close, p)
    out["rsi_14"] = rsi(close, 14)
    out["atr_14"] = atr(df, 14)
    out["atr_pct"] = out["atr_14"] / close.replace(0.0, np.nan)
    out["atr_percentile"] = atr_percentile(df, 14)
    out = out.join(bollinger(close, 20, 2.0))
    out = out.join(adx(df, 14))
    out = out.join(donchian(df, 20))
    out["obv"] = obv(df)
    out["rel_volume"] = relative_volume(df, 20)
    out["vwap"] = vwap(df)
    out["ret_1"] = close.pct_change(1)
    out["ret_5"] = close.pct_change(5)
    out["ret_20"] = close.pct_change(20)
    out["realized_vol_20"] = close.pct_change().rolling(20, min_periods=10).std(ddof=0) * np.sqrt(252)
    return out


def decision_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Karar aninda BILINEBILIR degerler. Her sey bir mum kaydirilmis.

    Bir stratejinin `evaluate()` fonksiyonu YALNIZCA bunu gormeli.
    Ham `compute_all` ciktisini strateji icinde kullanmak look-ahead'dir.

    Fiyat sutunlari da kaydirilir: t anindaki karar, t-1 mumunun kapanisi
    ve o ana kadarki gostergelerle verilir; giris fiyati t mumunun
    ACILISIDIR (backtest motoru bunu boyle uygular).
    """
    _require(df)
    ind = compute_all(df).shift(1)
    prev = df[list(OHLCV)].shift(1).add_prefix("prev_")
    out = ind.join(prev)
    if "ts" in df.columns:
        out.insert(0, "ts", df["ts"])
    out["open"] = df["open"]  # t mumunun acilisi karar aninda BILINIR

    # ─── DOLAR HACMI: LIKIDITE OLCUSU ─────────────────────────────
    #
    # `rel_volume` hisseyi KENDI gecmisiyle kiyaslar; iki hisse
    # arasinda likidite karsilastirmasi YAPAMAZ. 300 $'lik bir hisse
    # 100.000 lotla 30 M$ doner, 0.50 $'lik bir hisse ayni lotla
    # 50 bin $ — ikisinin `rel_volume`u ayni olabilir ama spread
    # bambaska olur.
    #
    # Evren 195'ten 740'a cikinca bu olcu zorunlu hale geldi:
    # olculdu (2026-09-14), 740 sembolun 102'si config'in kendi
    # hacim esigini (20 M$) ihlal ediyordu — biri 52 kat altinda.
    #
    # Kaydirilmis seriden hesaplanir: t anindaki karar t-1'e kadarki
    # hacmi bilir, t'nin hacmini BILEMEZ.
    hacim = df["volume"].shift(1)
    kapanis = df["close"].shift(1)
    out["dollar_volume_20"] = (hacim * kapanis).rolling(20, min_periods=5).median()
    return out
