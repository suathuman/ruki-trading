"""Ruki veritabani semasi (Bolum 19.3).

Tasarim notu: `trades` tablosu Reflect icin BASTAN dogru kurulmak zorunda
(Bolum 22, Faz 2). Ex-ante gerekce alanlari NOT NULL'dir; cunku sonradan
yazilan gerekce her zaman uydurmadir (Bolum 17.1). Bir islem, gerekcesi
olmadan bu tabloya yazilamaz — sema seviyesinde imkansiz.

Zaman disiplini: DB'deki HER zaman damgasi tz-aware UTC. Seans/blackout
hesaplari America/New_York'ta yapilir, sonuc UTC'ye cevrilip saklanir.
"""

from __future__ import annotations

import enum
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum as SAEnum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import JSON, TypeDecorator


class JSONBCompat(TypeDecorator):
    """Postgres'te JSONB, digerlerinde JSON.

    Prod Postgres; testler SQLite'ta da kosabilsin diye bu adaptor var.
    Uretim davranisi degismez, sadece tasiyici tip degisir.
    """

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):  # noqa: ANN001, ANN201
        if dialect.name == "postgresql":
            return dialect.type_descriptor(JSONB())
        return dialect.type_descriptor(JSON())


class UTCDateTime(TypeDecorator):
    """tz-aware UTC zorlayan zaman damgasi.

    Naive datetime yazmaya calisan kod burada patlar. Bolum 20.1: sunucu
    saati 2 sn kaysa mum agregasyonu SESSIZCE bozulur — sessiz bozulmayi
    gurultulu hataya cevirmek icin.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):  # noqa: ANN001, ANN201
        if value is None:
            return None
        if not isinstance(value, datetime):
            raise TypeError(f"datetime bekleniyordu, {type(value)!r} geldi")
        if value.tzinfo is None:
            raise ValueError("naive datetime yasak: her zaman damgasi tz-aware UTC olmali")
        return value.astimezone(timezone.utc)

    def process_result_value(self, value, dialect):  # noqa: ANN001, ANN201
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


# SQLite, BigInteger birincil anahtari OTOMATIK ARTIRMAZ; yalnizca
# INTEGER PRIMARY KEY icin rowid takma adi uygular. Postgres'te ise
# BigInteger dogru secimdir (mum tablosu milyonlara cikar).
#
# Bu variant ikisini de dogru yapar: prod'da BIGINT, testte INTEGER.
# Ayrimi gormezden gelmek, testlerin uretimden farkli bir semada
# kosmasi demekti — sessiz ve tehlikeli.
BigIntPK = BigInteger().with_variant(Integer, "sqlite")


class Base(DeclarativeBase):
    pass


# --------------------------------------------------------------------------
# Numaralandirmalar
# --------------------------------------------------------------------------


class Direction(str, enum.Enum):
    LONG = "long"
    SHORT = "short"


class ExitReason(str, enum.Enum):
    STOP = "stop"
    TARGET = "target"
    TIME = "time"
    MANUAL = "manual"
    KILLSWITCH = "killswitch"
    RECONCILE = "reconcile"


class ErrorCategory(str, enum.Enum):
    """Bolum 17.3 hata taksonomisi."""

    A = "A"  # Strateji mantigi yanlisti
    B = "B"  # Strateji dogru, rejim yanlisti
    C = "C"  # Yurutme kotuydu
    D = "D"  # Pozisyon boyutu yanlisti
    E = "E"  # Dogru karar, kotu sonuc -> HICBIR SEY YAPMA


class SignalOutcome(str, enum.Enum):
    ACCEPTED = "accepted"
    REJECTED_COST = "rejected_cost"
    REJECTED_RISK = "rejected_risk"
    REJECTED_BLACKOUT = "rejected_blackout"
    ABSTAINED = "abstained"


# --------------------------------------------------------------------------
# Referans veriler
# --------------------------------------------------------------------------


class Symbol(Base):
    __tablename__ = "symbols"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticker: Mapped[str] = mapped_column(String(16), unique=True, index=True)
    name: Mapped[str | None] = mapped_column(String(128))
    sector: Mapped[str | None] = mapped_column(String(64), index=True)
    industry: Mapped[str | None] = mapped_column(String(96))
    exchange: Mapped[str | None] = mapped_column(String(32))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Survivorship bias korumasi (Bolum 15.2): delisted semboller SILINMEZ,
    # tarihi isaretlenir. Backtest evreni o tarihte gecerli olani kullanir.
    delisted_on: Mapped[datetime | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=lambda: datetime.now(timezone.utc)
    )

    instrument: Mapped[Instrument | None] = relationship(back_populates="symbol", uselist=False)


class Instrument(Base):
    """Capital.com epic onbellegi.

    Spesifikasyonda yoktu, sart: ticker != epic ve her ABD hissesinin
    Capital.com'da CFD'si yok. Epic'i cozulemeyen sembol sinyal uretemez.
    """

    __tablename__ = "instruments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol_id: Mapped[int] = mapped_column(ForeignKey("symbols.id"), unique=True)
    broker: Mapped[str] = mapped_column(String(32), index=True)
    epic: Mapped[str] = mapped_column(String(64), index=True)
    instrument_name: Mapped[str | None] = mapped_column(String(128))
    margin_rate: Mapped[float] = mapped_column(Float, default=0.20)
    min_deal_size: Mapped[float] = mapped_column(Float, default=1.0)
    deal_size_step: Mapped[float] = mapped_column(Float, default=1.0)
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    is_tradable: Mapped[bool] = mapped_column(Boolean, default=True)
    refreshed_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=lambda: datetime.now(timezone.utc)
    )

    symbol: Mapped[Symbol] = relationship(back_populates="instrument")

    __table_args__ = (UniqueConstraint("broker", "epic", name="uq_instrument_broker_epic"),)


class Candle(Base):
    __tablename__ = "candles"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    timeframe: Mapped[str] = mapped_column(String(8))  # 1m 5m 15m 1h 1d
    ts: Mapped[datetime] = mapped_column(UTCDateTime)  # mum ACILIS zamani, UTC
    open: Mapped[float] = mapped_column(Float)
    high: Mapped[float] = mapped_column(Float)
    low: Mapped[float] = mapped_column(Float)
    close: Mapped[float] = mapped_column(Float)
    volume: Mapped[float] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(24), default="yfinance")

    __table_args__ = (
        UniqueConstraint("ticker", "timeframe", "ts", name="uq_candle"),
        Index("ix_candle_lookup", "ticker", "timeframe", "ts"),
        CheckConstraint("high >= low", name="ck_candle_high_ge_low"),
        CheckConstraint("volume >= 0", name="ck_candle_volume_nonneg"),
    )


# --------------------------------------------------------------------------
# Haber
# --------------------------------------------------------------------------


class NewsItem(Base):
    __tablename__ = "news"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    external_id: Mapped[str] = mapped_column(String(128), unique=True)
    source: Mapped[str] = mapped_column(String(32), index=True)
    published_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    ingested_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=lambda: datetime.now(timezone.utc)
    )
    tickers: Mapped[list] = mapped_column(JSONBCompat, default=list)
    headline: Mapped[str] = mapped_column(Text)
    body: Mapped[str | None] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(Text)
    form_type: Mapped[str | None] = mapped_column(String(16))  # 8-K, 10-Q, 4 ...
    # Kural tabanli skorlama (v1, LLM'siz)
    direction: Mapped[float | None] = mapped_column(Float)  # -1..+1
    importance: Mapped[float | None] = mapped_column(Float)  # 0..1
    score_rationale: Mapped[dict | None] = mapped_column(JSONBCompat)

    __table_args__ = (Index("ix_news_recent", "published_at", "source"),)


# --------------------------------------------------------------------------
# Sinyal ve islem
# --------------------------------------------------------------------------


class SignalRecord(Base):
    """Uretilen HER sinyal — reddedilenler dahil.

    Reddedilenleri saklamak sart: 'maliyet filtresi neyi elediyse dogru
    eledi mi' sorusu ancak boyle cevaplanir (Bolum 13.4).
    """

    __tablename__ = "signals"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    direction: Mapped[Direction] = mapped_column(SAEnum(Direction, native_enum=False))
    confluence_score: Mapped[float] = mapped_column(Float)
    regime: Mapped[str] = mapped_column(String(16))
    triggering_strategies: Mapped[list] = mapped_column(JSONBCompat, default=list)
    strategy_versions: Mapped[dict] = mapped_column(JSONBCompat, default=dict)
    entry_price: Mapped[float] = mapped_column(Float)
    stop_price: Mapped[float] = mapped_column(Float)
    target_price: Mapped[float] = mapped_column(Float)
    expected_value_usd: Mapped[float] = mapped_column(Float)
    estimated_cost_usd: Mapped[float] = mapped_column(Float)
    confidence: Mapped[float] = mapped_column(Float)
    outcome: Mapped[SignalOutcome] = mapped_column(SAEnum(SignalOutcome, native_enum=False))
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    feature_snapshot: Mapped[dict] = mapped_column(JSONBCompat, default=dict)

    trade: Mapped[Trade | None] = relationship(back_populates="signal", uselist=False)


class Trade(Base):
    """Islem defteri — Bolum 19.3'un tam semasi.

    Ex-ante alanlari (neden_calismali / neden_yanilmis_olurum / beklenen
    deger / tahmini maliyet / guven) NOT NULL. Bolum 17.1: gerekce ONCE
    yazilmali ki sonra denetlenebilsin.
    """

    __tablename__ = "trades"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    signal_id: Mapped[int | None] = mapped_column(ForeignKey("signals.id"))
    deal_reference: Mapped[str] = mapped_column(String(64), unique=True)  # idempotency
    broker_deal_id: Mapped[str | None] = mapped_column(String(64))

    timestamp_open: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    timestamp_close: Mapped[datetime | None] = mapped_column(UTCDateTime)

    ticker: Mapped[str] = mapped_column(String(16), index=True)
    sector: Mapped[str | None] = mapped_column(String(64))
    direction: Mapped[Direction] = mapped_column(SAEnum(Direction, native_enum=False))
    entry_price: Mapped[float] = mapped_column(Float)
    size: Mapped[float] = mapped_column(Float)
    stop: Mapped[float] = mapped_column(Float)
    target: Mapped[float] = mapped_column(Float)

    # --- ex-ante gerekce (Bolum 17.1) — SONRADAN YAZILAMAZ ---
    neden_calismali: Mapped[str] = mapped_column(Text, nullable=False)
    neden_yanilmis_olurum: Mapped[str] = mapped_column(Text, nullable=False)
    beklenen_deger_usd: Mapped[float] = mapped_column(Float, nullable=False)
    tahmini_maliyet_usd: Mapped[float] = mapped_column(Float, nullable=False)
    guven_skoru: Mapped[float] = mapped_column(Float, nullable=False)

    # --- tetikleyiciler ---
    triggering_strategies: Mapped[list] = mapped_column(JSONBCompat, default=list)
    strategy_versions: Mapped[dict] = mapped_column(JSONBCompat, default=dict)
    confluence_score: Mapped[float] = mapped_column(Float)
    regime: Mapped[str] = mapped_column(String(16), index=True)

    # --- anlik goruntu (Bolum 17.2, 60-80 ozellik) ---
    feature_snapshot: Mapped[dict] = mapped_column(JSONBCompat, default=dict)
    news_context: Mapped[dict] = mapped_column(JSONBCompat, default=dict)

    # --- sonuc ---
    exit_price: Mapped[float | None] = mapped_column(Float)
    exit_reason: Mapped[ExitReason | None] = mapped_column(SAEnum(ExitReason, native_enum=False))
    pnl_usd: Mapped[float | None] = mapped_column(Float)
    pnl_pct: Mapped[float | None] = mapped_column(Float)
    holding_period_seconds: Mapped[int | None] = mapped_column(Integer)
    realized_spread_usd: Mapped[float | None] = mapped_column(Float)
    realized_slippage_usd: Mapped[float | None] = mapped_column(Float)
    financing_cost_usd: Mapped[float | None] = mapped_column(Float)

    # --- reflect ---
    error_category: Mapped[ErrorCategory | None] = mapped_column(
        SAEnum(ErrorCategory, native_enum=False)
    )
    error_rationale: Mapped[str | None] = mapped_column(Text)
    attribution: Mapped[dict | None] = mapped_column(JSONBCompat)

    # --- vergi (Bolum 21.3) ---
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    """Islemin para birimi. Isvicre'de beyan CHF cinsinden yapilir."""

    chf_rate_open: Mapped[float | None] = mapped_column(Float)
    """Acilis anindaki para birimi -> CHF kuru.

    Bolum 21.3 vergi beyani icin kur ZORUNLU kilar. Kuru sonradan
    hesaplamak yanlistir: vergi acisindan gecerli olan ISLEM ANINDAKI
    kurdur ve o an gecince bir daha bilinemez (tarihsel kur verisi
    gunluk cozunurluktedir, islem ani degil).
    """

    chf_rate_close: Mapped[float | None] = mapped_column(Float)

    # --- baglam ---
    equity_at_open: Mapped[float] = mapped_column(Float)
    leverage_used: Mapped[float] = mapped_column(Float)
    drawdown_at_open: Mapped[float] = mapped_column(Float)
    margin_used_usd: Mapped[float] = mapped_column(Float, default=0.0)
    environment: Mapped[str] = mapped_column(String(8), index=True)

    signal: Mapped[SignalRecord | None] = relationship(back_populates="trade")

    __table_args__ = (
        CheckConstraint("size > 0", name="ck_trade_size_positive"),
        CheckConstraint("guven_skoru >= 0 AND guven_skoru <= 1", name="ck_trade_confidence_range"),
        CheckConstraint(
            "length(neden_calismali) > 0 AND length(neden_yanilmis_olurum) > 0",
            name="ck_trade_rationale_nonempty",
        ),
        Index("ix_trade_open_env", "environment", "timestamp_open"),
    )

    @property
    def is_closed(self) -> bool:
        return self.timestamp_close is not None

    @property
    def notional(self) -> float:
        return abs(self.size * self.entry_price)


class Position(Base):
    """Acik pozisyonlarin yerel gorunumu. Mutabakat (Bolum 14.3) bunu duzeltir."""

    __tablename__ = "positions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trade_id: Mapped[int | None] = mapped_column(ForeignKey("trades.id"))
    ticker: Mapped[str] = mapped_column(String(16), index=True)
    epic: Mapped[str | None] = mapped_column(String(64))
    direction: Mapped[Direction] = mapped_column(SAEnum(Direction, native_enum=False))
    size: Mapped[float] = mapped_column(Float)
    entry_price: Mapped[float] = mapped_column(Float)
    stop: Mapped[float | None] = mapped_column(Float)
    target: Mapped[float | None] = mapped_column(Float)
    opened_at: Mapped[datetime] = mapped_column(UTCDateTime)
    last_synced_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    broker_deal_id: Mapped[str | None] = mapped_column(String(64), index=True)
    is_open: Mapped[bool] = mapped_column(Boolean, default=True, index=True)

    signal_snapshot: Mapped[dict] = mapped_column(JSONBCompat, default=dict)
    """Pozisyonu doguran sinyalin YENIDEN KURULABILIR ozeti.

    NEDEN GEREKLI: pozisyonlar yalnizca surec belleginde yasiyordu.
    Surec her yeniden basladiginda (cokme, makine yeniden baslatma,
    launchd) pozisyonlarini UNUTUYOR, mutabakat brokerdeki pozisyonu
    "ghost" sayiyor ve sistem kendini duraklatip BIR INSAN BEKLIYORDU.

    Broker "hangi pozisyon acik"i soyler ama "neden acildi"yi bilmez.
    Su alanlar olmadan pozisyon yeniden sahiplenilse bile YONETILEMEZ:

        max_holding_days  -> sure bazli cikis ne zaman tetiklenecek
        trail_atr         -> takip stopu hangi mesafeden takip edecek
        rationale         -> islem defterinin ex-ante gerekcesi (Bolum 17.1)
        confidence/strategy/regime -> kalibrasyon ve raporlama

    Gerekce ozellikle onemli: yeniden baslatmada uydurulan bir gerekce,
    sonucu bilen bir gerekce olurdu. Burada saklanan, pozisyon
    ACILMADAN ONCE muhurlenmis olandir.
    """


class CostRecord(Base):
    """Gerceklesen maliyet olcumu (Bolum 13.4). Tahmin degil, olcum."""

    __tablename__ = "costs"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    trade_id: Mapped[int] = mapped_column(ForeignKey("trades.id"), index=True)
    recorded_at: Mapped[datetime] = mapped_column(UTCDateTime)
    strategy: Mapped[str] = mapped_column(String(48), index=True)
    ticker: Mapped[str] = mapped_column(String(16))
    regime: Mapped[str] = mapped_column(String(16))
    hour_of_day_utc: Mapped[int] = mapped_column(Integer)
    modeled_cost_usd: Mapped[float] = mapped_column(Float)
    realized_cost_usd: Mapped[float] = mapped_column(Float)
    modeled_slippage_usd: Mapped[float] = mapped_column(Float)
    realized_slippage_usd: Mapped[float] = mapped_column(Float)

    @property
    def slippage_ratio(self) -> float:
        """Gerceklesen / modellenen. 1.5 ustu -> strateji agirligi duser."""
        if self.modeled_cost_usd <= 0:
            return float("inf") if self.realized_cost_usd > 0 else 1.0
        return self.realized_cost_usd / self.modeled_cost_usd


class EquityPoint(Base):
    __tablename__ = "equity_curve"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    equity_usd: Mapped[float] = mapped_column(Float)
    peak_equity_usd: Mapped[float] = mapped_column(Float)
    drawdown_pct: Mapped[float] = mapped_column(Float)
    open_positions: Mapped[int] = mapped_column(Integer, default=0)
    gross_notional_usd: Mapped[float] = mapped_column(Float, default=0.0)
    margin_used_usd: Mapped[float] = mapped_column(Float, default=0.0)
    environment: Mapped[str] = mapped_column(String(8), index=True)


class CalibrationRecord(Base):
    """Bolum 12.3a — guven olculmeden kaldiraca dokunamaz."""

    __tablename__ = "calibration_records"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    trade_id: Mapped[int] = mapped_column(ForeignKey("trades.id"), unique=True)
    predicted_probability: Mapped[float] = mapped_column(Float)
    realized_outcome: Mapped[int] = mapped_column(Integer)  # 1 kazanc, 0 kayip
    recorded_at: Mapped[datetime] = mapped_column(UTCDateTime)


class Hypothesis(Base):
    """Ruki Learn ve Ruki Reflect ciktilarinin ORTAK kaydi.

    Bolum 17.6: Ruki'nin kendi islemlerinden cikardigi ders, YouTube'dan
    cikardigi ders kadar supheyle karsilanir. Ayni tabloda, ayni hattan.
    """

    __tablename__ = "hypotheses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), index=True)
    canonical_key: Mapped[str] = mapped_column(String(160), index=True)
    origin: Mapped[str] = mapped_column(String(16))  # learn | reflect
    source_type: Mapped[str | None] = mapped_column(String(32))
    source_ref: Mapped[str | None] = mapped_column(Text)
    spec: Mapped[dict] = mapped_column(JSONBCompat, default=dict)
    claimed_success: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(24), default="proposed", index=True)
    sample_size: Mapped[int | None] = mapped_column(Integer)
    profit_factor: Mapped[float | None] = mapped_column(Float)
    sharpe: Mapped[float | None] = mapped_column(Float)
    deflated_sharpe: Mapped[float | None] = mapped_column(Float)
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    tested_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=lambda: datetime.now(timezone.utc)
    )


class SystemEvent(Base):
    """Kill switch, mutabakat uyusmazligi, feed kopmasi — operasyonel hafiza."""

    __tablename__ = "system_events"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    severity: Mapped[str] = mapped_column(String(16), index=True)
    kind: Mapped[str] = mapped_column(String(48), index=True)
    message: Mapped[str] = mapped_column(Text)
    context: Mapped[dict | None] = mapped_column(JSONBCompat)
    environment: Mapped[str] = mapped_column(String(8))
