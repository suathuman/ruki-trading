"""Veri tazeligi izleme — 8 aylik birikimi koruyan katman.

KORUNAN SENARYO:
  Cron her gun calisir, bir gun sessizce basarisiz olur (yfinance API
  degisir, disk dolar, DB duser), kimse fark etmez. Uc ay sonra karar
  vermeye kalkildiginda veri yoktur.

  Bu, gunluk mumlarda telafi edilebilir bir sorundur (gecmis kaybolmaz).
  Ama INTRADAY veride KALICI KAYIPTIR: ucretsiz kaynak yalnizca son ~60
  gunu verir, o pencere kaydiginda geride birakilan gunler bir daha
  alinamaz.

  Yani sessiz basarisizlik, 8 aylik shadow mode yatirimini yok edebilir.

TASARIM:
  Her veri kaynagi icin bir TAZELIK BUTCESI tanimlanir. Butce asilirsa
  once uyari, sonra kritik alarm uretilir. Sistem "muhtemelen iyidir"
  demez — Bolum 7.6'nin ruhu: suphe varsa gurultu cikar.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import Enum

from src.utils.timeutils import now_utc


class HealthLevel(str, Enum):
    OK = "ok"
    WARNING = "warning"
    CRITICAL = "critical"

    @property
    def marker(self) -> str:
        return {"ok": "  ", "warning": "! ", "critical": "!!"}[self.value]


@dataclass(frozen=True)
class FreshnessBudget:
    """Bir veri kaynagi icin tazelik beklentisi."""

    name: str
    warning_days: int
    critical_days: int
    is_recoverable: bool
    """Gecmis veri sonradan telafi edilebilir mi?

    Gunluk mumlar: EVET (yillar geriye alinabilir).
    Intraday: HAYIR (kayan pencere, gecen gun kalici kayip).
    Bu ayrim alarm siddetini belirler.
    """
    description: str = ""

    def level(self, age_days: float | None) -> HealthLevel:
        if age_days is None:
            return HealthLevel.CRITICAL
        if age_days >= self.critical_days:
            return HealthLevel.CRITICAL
        if age_days >= self.warning_days:
            return HealthLevel.WARNING
        return HealthLevel.OK


# Butceler. Intraday'in siki tutulmasi kasitli: kayip kalicidir.
BUDGETS: dict[str, FreshnessBudget] = {
    "candles_1d": FreshnessBudget(
        name="gunluk mumlar",
        warning_days=4,
        critical_days=10,
        is_recoverable=True,
        description="Gecmis telafi edilebilir; gecikme rahatsiz edici ama olumcul degil.",
    ),
    "candles_15m": FreshnessBudget(
        name="15dk mumlar (intraday)",
        warning_days=2,
        critical_days=5,
        is_recoverable=False,
        description=(
            "KAYAN PENCERE (~60 gun). Bugun indirilmeyen gun YARIN ALINAMAZ. "
            "Gecikme KALICI VERI KAYBIDIR."
        ),
    ),
    "news_edgar": FreshnessBudget(
        name="SEC EDGAR dosyalamalari",
        warning_days=10,
        critical_days=30,
        is_recoverable=True,
        description="submissions API tam gecmisi verir; telafi edilebilir.",
    ),
    "earnings_surprises": FreshnessBudget(
        name="kazanc surprizleri (SUE)",
        warning_days=30,
        critical_days=90,
        is_recoverable=True,
        description="XBRL tam gecmisi verir; ceyreklik guncelleme yeterli.",
    ),
    "shadow_signals": FreshnessBudget(
        name="shadow mode kayitlari",
        warning_days=5,
        critical_days=14,
        is_recoverable=False,
        description=(
            "Taze orneklem GUNU GUNUNE birikir. Kacan gun, coklu test "
            "sorununu cozecek orneklemden eksilir."
        ),
    ),
}


@dataclass
class SourceHealth:
    key: str
    budget: FreshnessBudget
    last_seen: datetime | None
    row_count: int = 0
    detail: str = ""
    never_started: bool = False
    """Kaynak hic veri uretmedi mi?

    "HIC BASLAMADI" ile "CALISIYORDU, DURDU" farkli sorunlardir:
      - hic baslamadi -> kurulum eksik, kurtarilacak veri yok
      - durdu         -> birikim kesildi, HER GECEN GUN KAYIP

    Ikisini ayni siddette raporlamak, gercek acil durumu gurultuye
    gomer. Yeni kurulan bir sistemde her kaynak "hic baslamadi"dir ve
    bu bir alarm sebebi degildir.
    """

    @property
    def age_days(self) -> float | None:
        if self.last_seen is None:
            return None
        return (now_utc() - self.last_seen).total_seconds() / 86400

    @property
    def level(self) -> HealthLevel:
        if self.never_started:
            # Kurulum eksikligi bir UYARIDIR, kayip alarmi degil.
            return HealthLevel.WARNING
        return self.budget.level(self.age_days)

    @property
    def is_healthy(self) -> bool:
        return self.level is HealthLevel.OK

    def render(self) -> str:
        if self.never_started:
            age = "henuz baslamadi"
        elif self.last_seen is None:
            age = "VERI YOK"
        else:
            age = f"{self.age_days:.1f} gun once"
        line = (
            f"{self.level.marker} {self.budget.name:<28} {age:>16}  "
            f"{self.row_count:>10,} kayit"
        )
        # Kalici kayip UYARISI yalnizca birikim BASLAMIS ve KESILMISSE
        # anlamlidir; hic baslamamis bir kaynakta kaybedilecek sey yok.
        if (
            not self.never_started
            and self.level is not HealthLevel.OK
            and not self.budget.is_recoverable
        ):
            line += "   <- KALICI KAYIP RISKI"
        return line


@dataclass
class HealthReport:
    sources: list[SourceHealth] = field(default_factory=list)
    checked_at: datetime = field(default_factory=now_utc)

    @property
    def level(self) -> HealthLevel:
        if any(s.level is HealthLevel.CRITICAL for s in self.sources):
            return HealthLevel.CRITICAL
        if any(s.level is HealthLevel.WARNING for s in self.sources):
            return HealthLevel.WARNING
        return HealthLevel.OK

    @property
    def is_healthy(self) -> bool:
        return self.level is HealthLevel.OK

    @property
    def unrecoverable_at_risk(self) -> list[SourceHealth]:
        """Telafi EDILEMEZ ve birikimi KESILMIS kaynaklar.

        Bunlar en acil olanlardir: her gecen gun kalici kayip. Hic
        baslamamis kaynaklar BURAYA GIRMEZ — orada kaybedilecek bir sey
        henuz yok, yalnizca kurulum eksik.
        """
        return [
            s for s in self.sources
            if not s.budget.is_recoverable
            and not s.never_started
            and s.level is not HealthLevel.OK
        ]

    @property
    def not_started(self) -> list[SourceHealth]:
        return [s for s in self.sources if s.never_started]

    def alert_text(self) -> str | None:
        """Alarm defterine yazilacak metin; sorun yoksa None."""
        problems = [s for s in self.sources if s.level is not HealthLevel.OK]
        if not problems:
            return None
        lines = [f"VERI TAZELIGI — {self.level.value.upper()}"]
        for source in problems:
            if source.never_started:
                lines.append(f"  {source.budget.name}: henuz baslamadi (kurulum)")
                continue
            age = f"{source.age_days:.1f} gun" if source.age_days is not None else "VERI YOK"
            lines.append(f"  {source.budget.name}: {age}")
            if not source.budget.is_recoverable:
                lines.append("    KALICI KAYIP RISKI — birikim durmus olabilir")
        return "\n".join(lines)

    def render(self) -> str:
        lines = [
            "VERI TAZELIGI",
            "─" * 72,
        ]
        lines += [s.render() for s in self.sources]
        lines.append("─" * 72)
        lines.append(f"  genel durum: {self.level.value.upper()}")

        pending = self.not_started
        if pending:
            lines.append("")
            lines.append("  Henuz baslamamis (kurulum):")
            for source in pending:
                lines.append(f"    {source.budget.name}")

        at_risk = self.unrecoverable_at_risk
        if at_risk:
            lines.append("")
            lines.append("  ACIL — telafi edilemez kaynaklarda gecikme:")
            for source in at_risk:
                lines.append(f"    {source.budget.name}: {source.budget.description}")
        return "\n".join(lines)


def check_health(session=None, shadow_store=None) -> HealthReport:  # noqa: ANN001
    """Tum veri kaynaklarinin tazeligini olcer.

    Args:
        session: acik bir DB oturumu; None ise kendi acar.
        shadow_store: `ShadowStore`; None ise varsayilan yol.
    """
    report = HealthReport()

    owns_session = session is None
    if owns_session:
        from src.db.session import get_engine, get_session_factory

        get_engine()
        session = get_session_factory()()

    try:
        from sqlalchemy import func, select

        from src.db.models import Candle, NewsItem

        for timeframe, key in (("1d", "candles_1d"), ("15m", "candles_15m")):
            row = session.execute(
                select(func.max(Candle.ts), func.count())
                .select_from(Candle)
                .where(Candle.timeframe == timeframe)
            ).one()
            report.sources.append(
                SourceHealth(key, BUDGETS[key], row[0], row[1] or 0)
            )

        news = session.execute(
            select(func.max(NewsItem.published_at), func.count())
            .select_from(NewsItem)
            .where(NewsItem.source == "edgar")
        ).one()
        report.sources.append(
            SourceHealth("news_edgar", BUDGETS["news_edgar"], news[0], news[1] or 0)
        )
    finally:
        if owns_session:
            session.close()

    report.sources.append(_check_surprises())
    report.sources.append(_check_shadow(shadow_store))
    return report


def _check_surprises() -> SourceHealth:
    import json
    from pathlib import Path

    from src.utils.timeutils import UTC

    path = Path(__file__).resolve().parents[2] / "data" / "earnings_surprises.json"
    if not path.exists():
        return SourceHealth("earnings_surprises", BUDGETS["earnings_surprises"], None)

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        rows = payload.get("surprizler", [])
        latest = max((date.fromisoformat(r["filed"]) for r in rows), default=None)
    except (json.JSONDecodeError, KeyError, ValueError):
        return SourceHealth(
            "earnings_surprises", BUDGETS["earnings_surprises"], None,
            detail="dosya okunamadi",
        )

    last_seen = (
        datetime(latest.year, latest.month, latest.day, tzinfo=UTC) if latest else None
    )
    return SourceHealth(
        "earnings_surprises", BUDGETS["earnings_surprises"], last_seen, len(rows)
    )


def _check_shadow(store=None) -> SourceHealth:  # noqa: ANN001
    from src.shadow.store import ShadowStore

    store = store or ShadowStore()
    records = store.load()
    live = [r for r in records if not r.is_backfill]
    latest = max((r.recorded_at for r in live), default=None)
    return SourceHealth(
        "shadow_signals", BUDGETS["shadow_signals"], latest, len(live),
        detail=f"{len(records) - len(live)} backfill haric",
        never_started=not live,
    )
