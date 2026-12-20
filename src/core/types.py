"""Cekirdek alan tipleri.

Bu tipler zincirin TAMAMINDA ayni: backtest, kendi paper motorumuz ve
canli yurutme ayni `Signal` nesnesini ayni `Strategy.evaluate()`ten alir
(Bolum 9.3). Ayri tip = ayri kod yolu = yalan soyleyen backtest.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

import pandas as pd

from src.config.schema import Regime


class Direction(str, Enum):
    LONG = "long"
    SHORT = "short"

    @property
    def sign(self) -> int:
        return 1 if self is Direction.LONG else -1


@dataclass(frozen=True)
class Rationale:
    """Ex-ante gerekce (Bolum 17.1).

    Bu nesne sinyalin PARCASIDIR, sonradan eklenen bir alan degil.
    "Sonradan yazilan gerekce her zaman uydurmadir" — olayi bildikten
    sonra kusursuz aciklama uretilir. Gerekce once yazilmali ki sonra
    denetlenebilsin.
    """

    neden_calismali: str
    neden_yanilmis_olurum: str

    def __post_init__(self) -> None:
        if not self.neden_calismali.strip():
            raise ValueError("neden_calismali bos olamaz — gerekcesiz sinyal kabul edilmez")
        if not self.neden_yanilmis_olurum.strip():
            raise ValueError(
                "neden_yanilmis_olurum bos olamaz — tezin nasil gecersiz olacagi "
                "yazilmadan pozisyon acilmaz"
            )


@dataclass(frozen=True)
class Signal:
    """Bir stratejinin urettigi aday. Emir DEGILDIR.

    Sinyal ile emir arasinda uc kapi vardir: sinyal birlestirme (Bolum 10),
    maliyet filtresi (Bolum 13.2) ve risk motoru (Bolum 11). Ucunu de
    gecmeyen sinyal yalnizca bir kayittir.
    """

    ticker: str
    direction: Direction
    entry_price: float
    stop_price: float
    target_price: float
    confidence: float
    strategy: str
    strategy_version: str
    rationale: Rationale
    ts: datetime
    regime: Regime
    features: dict = field(default_factory=dict)
    max_holding_days: float | None = None
    """SURE BAZLI CIKIS — takvimle belirlenen kapanis.

    Bazi stratejilerin tezi bir FIYAT seviyesine degil bir SUREYE
    baglidir. Ornek: kazanc suruklemesi (PEAD) "aciklamadan sonraki 5
    gun" penceresinde olculur; o pencere bitince tez de biter ve
    pozisyon tutmanin gerekcesi kalmaz.

    Stop yine de ZORUNLUDUR (Bolum 11.6): sure bazli cikis, felaket
    korumasi yerine gecmez — yalnizca normal cikis yolunu belirler.
    """

    expected_return_pct: float | None = None
    """SURE BAZLI TEZIN OLCULEN BEKLENEN GETIRISI (oran, ornek 0.00575).

    NEDEN VAR: maliyet filtresi beklenen degeri
    `p x (hedef - giris) - (1-p) x (giris - stop)` ile hesaplar. Bu
    formul FIYAT HEDEFLI stratejiler icindir — "hedefe mi once varir,
    stopa mi" sorusunu modeller.

    `max_holding_days` ile calisan bir stratejide bu soru YANLIS
    SORUDUR: cikis takvimle olur, hedefe carpmayla degil. O stratejide
    `target_price` yalnizca bir referanstir ve beklenen degeri ondan
    turetmek olculen tezle ilgisi olmayan bir sayi uretir.

    OLCULEN ORNEK — earnings_drift, DELL:
        hedef +2.5 ATR, stop -3.0 ATR  ->  R:R 0.83
        p = 0.485  ->  BD = -41.28 $   (NEGATIF)
      Oysa stratejinin olculen tezi "5 gunde CAR5 +%0.575"tir ve o
      pozitiftir. Filtre stratejiyi hic tasimadigi bir iddia uzerinden
      reddediyordu.

    Ayarlandiginda maliyet filtresi beklenen degeri BURADAN alir:
        BD = expected_return_pct x notional

    None ise fiyat hedefli model kullanilir (varsayilan davranis
    DEGISMEZ; yalnizca sure bazli stratejiler bu alani doldurur).
    """

    trail_atr: float | None = None
    """ATR TAKIP STOP (Bolum 9.2/1: "Donchian kirilimi + ATR takip stop").

    Ayarlandiginda stop, pozisyon lehte hareket ettikce ATR'nin bu kati
    kadar geriden TAKIP EDER; asla geri cekilmez.

    Neden onemli: trend takibi SISMAN KUYRUKLARLA calisir — kazananlarin
    kucuk bir kismi cok buyuk olur ve tum kaybi karsilar. Sabit bir hedef
    o kuyrugu KESER; %24 kazanma orani ve 1.25R ile negatif beklenti
    uretmenin en hizli yolu budur. Takip stopu kazanani serbest birakir,
    kaybi ise stop mesafesinde sabit tutar.
    """

    def __post_init__(self) -> None:
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError(f"confidence 0..1 araliginda olmali: {self.confidence}")
        if self.entry_price <= 0 or self.stop_price <= 0 or self.target_price <= 0:
            raise ValueError("fiyatlar pozitif olmali")
        # Stopun yanlis tarafta olmasi sessiz felakettir: pozisyon aninda
        # stoplanir veya hic stoplanmaz.
        if self.direction is Direction.LONG:
            if self.stop_price >= self.entry_price:
                raise ValueError(f"long sinyalde stop giristen dusuk olmali ({self.stop_price} >= {self.entry_price})")
            if self.target_price <= self.entry_price:
                raise ValueError("long sinyalde hedef giristen yuksek olmali")
        else:
            if self.stop_price <= self.entry_price:
                raise ValueError(f"short sinyalde stop giristen yuksek olmali ({self.stop_price} <= {self.entry_price})")
            if self.target_price >= self.entry_price:
                raise ValueError("short sinyalde hedef giristen dusuk olmali")

    @property
    def stop_distance(self) -> float:
        return abs(self.entry_price - self.stop_price)

    @property
    def target_distance(self) -> float:
        return abs(self.target_price - self.entry_price)

    @property
    def reward_risk(self) -> float:
        d = self.stop_distance
        return self.target_distance / d if d > 0 else 0.0


@dataclass
class MarketContext:
    """Bir stratejinin karar anindaki TUM gordugu.

    Kritik: `decision` cercevesi shift(1) uygulanmis degerler icerir
    (bkz. features/indicators.decision_frame). Strateji ham mumlara
    erisemez — erisebilseydi look-ahead kacinilmaz olurdu.
    """

    ticker: str
    ts: datetime
    decision: pd.Series           # karar aninda bilinen gostergeler
    regime: Regime
    sector: str | None = None
    reference_price: float = 0.0  # giris icin kullanilacak fiyat (t mumu acilisi)
    news_score: float = 0.0       # -1..+1
    news_importance: float = 0.0  # 0..1
    news_headline: str | None = None
    relative_strength: float | None = None
    beta: float | None = None
    history: pd.DataFrame | None = None  # gecmis mumlar (yapi analizi icin, t-1'e kadar)
    extras: dict = field(default_factory=dict)

    def feature(self, name: str, default: float | None = None) -> float | None:
        """Karar cercevesinden guvenli okuma."""
        if name not in self.decision.index:
            return default
        value = self.decision[name]
        if value is None or pd.isna(value):
            return default
        return float(value)

    def has(self, *names: str) -> bool:
        """Gerekli tum ozellikler mevcut mu.

        Eksik ozellik = sinyal uretme. Bolum 10.1: "karar veremiyorum"
        sistemin en degerli ciktisidir.
        """
        return all(self.feature(n) is not None for n in names)


@dataclass(frozen=True)
class Quote:
    """Anlik kotasyon. Bolum 7.3 kural 3: emir anindaki fiyat BROKERDAN alinir."""

    ticker: str
    bid: float
    ask: float
    ts: datetime

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2

    @property
    def spread(self) -> float:
        return self.ask - self.bid

    @property
    def spread_pct(self) -> float:
        return self.spread / self.mid if self.mid > 0 else float("inf")
