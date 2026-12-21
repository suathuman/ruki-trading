"""Yillik vergi raporu (Bolum 21.3).

  "Sistem tum islemleri vergi beyanina uygun formatta loglar (tarih,
   sembol, adet, fiyat, spread, para birimi, CHF kuru) ve YILLIK RAPOR
   uretir."

TASARIM ILKESI — RAPOR YORUM YAPMAZ:
  Bu modul vergi HESABI yapmaz ve vergi TAVSIYESI vermez. Yaptigi tek
  sey, islem defterini beyan icin kullanilabilir bir bicime cevirmek ve
  toplamlari gostermektir. Bolum 21'in basindaki uyari gecerlidir:

      "Bunlar bilgi amaclidir, hukuki veya vergi tavsiyesi degildir.
       Bir uzmana danisilmalidir."

  Ozellikle "gewerbsmassiger Wertschriftenhandler" siniflandirmasi
  (Bolum 21.2) bir HUKUK sorusudur; sistem buna karar veremez. Rapor
  yalnizca o degerlendirmeyi yapacak kisinin ihtiyac duyacagi sayilari
  (islem sayisi, tutma sureleri, kaldirac kullanimi) sunar.

KUR DISIPLINI:
  CHF karsiliklari, islem aninda KAYDEDILMIS kurdan hesaplanir. Kayit
  yoksa rapor bunu ISARETLER ve tahmini kur kullandigini belirtir —
  sessizce doldurmaz.
"""

from __future__ import annotations

import csv
import io
import logging
from dataclasses import dataclass, field
from datetime import datetime

from src.utils.timeutils import DISPLAY_TZ, ensure_utc

log = logging.getLogger(__name__)


@dataclass
class TaxRow:
    """Vergi beyanina uygun tek islem satiri."""

    opened: datetime
    closed: datetime
    ticker: str
    direction: str
    size: float
    entry_price: float
    exit_price: float
    currency: str
    pnl: float
    spread: float
    chf_rate_open: float | None
    chf_rate_close: float | None
    holding_days: float
    leverage_used: float
    environment: str

    @property
    def pnl_chf(self) -> float | None:
        """CHF karsiligi.

        KAPANIS kuru kullanilir: kazanc/kayip pozisyon kapandiginda
        realize olur ve o andaki kurla degerlenir.
        """
        if self.chf_rate_close is None:
            return None
        return self.pnl * self.chf_rate_close

    @property
    def spread_chf(self) -> float | None:
        if self.chf_rate_close is None:
            return None
        return self.spread * self.chf_rate_close

    @property
    def has_fx_record(self) -> bool:
        return self.chf_rate_open is not None and self.chf_rate_close is not None

    def as_dict(self) -> dict:
        return {
            "acilis": ensure_utc(self.opened).astimezone(DISPLAY_TZ).strftime("%Y-%m-%d %H:%M"),
            "kapanis": ensure_utc(self.closed).astimezone(DISPLAY_TZ).strftime("%Y-%m-%d %H:%M"),
            "sembol": self.ticker,
            "yon": self.direction,
            "adet": round(self.size, 6),
            "giris_fiyati": round(self.entry_price, 4),
            "cikis_fiyati": round(self.exit_price, 4),
            "para_birimi": self.currency,
            "kar_zarar": round(self.pnl, 2),
            "spread": round(self.spread, 4),
            "chf_kuru_acilis": round(self.chf_rate_open, 5) if self.chf_rate_open else "",
            "chf_kuru_kapanis": round(self.chf_rate_close, 5) if self.chf_rate_close else "",
            "kar_zarar_chf": round(self.pnl_chf, 2) if self.pnl_chf is not None else "",
            "tutma_gun": round(self.holding_days, 2),
            "kaldirac": round(self.leverage_used, 2),
            "ortam": self.environment,
        }


@dataclass
class TaxReport:
    """Bir vergi yilinin ozeti."""

    year: int
    rows: list[TaxRow] = field(default_factory=list)
    base_currency: str = "CHF"

    @property
    def n(self) -> int:
        return len(self.rows)

    @property
    def missing_fx(self) -> int:
        return sum(1 for r in self.rows if not r.has_fx_record)

    @property
    def gross_profit(self) -> float:
        return sum(r.pnl for r in self.rows if r.pnl > 0)

    @property
    def gross_loss(self) -> float:
        return -sum(r.pnl for r in self.rows if r.pnl < 0)

    @property
    def net_pnl(self) -> float:
        return sum(r.pnl for r in self.rows)

    @property
    def net_pnl_chf(self) -> float | None:
        values = [r.pnl_chf for r in self.rows if r.pnl_chf is not None]
        if len(values) != self.n:
            return None  # eksik kur varken toplam CHF verilmez
        return sum(values)

    @property
    def total_spread(self) -> float:
        return sum(r.spread for r in self.rows)

    @property
    def mean_holding_days(self) -> float:
        return sum(r.holding_days for r in self.rows) / self.n if self.n else 0.0

    @property
    def used_leverage(self) -> bool:
        return any(r.leverage_used > 1.0 for r in self.rows)

    def to_csv(self) -> str:
        """Beyan icin CSV. Sutun adlari Turkce, degerler ham."""
        if not self.rows:
            return ""
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=list(self.rows[0].as_dict()))
        writer.writeheader()
        for row in sorted(self.rows, key=lambda r: r.closed):
            writer.writerow(row.as_dict())
        return buffer.getvalue()

    def render(self) -> str:
        lines = [
            "═" * 66,
            f"VERGI RAPORU — {self.year}",
            "═" * 66,
            "",
            "  BU RAPOR HUKUKI VEYA VERGI TAVSIYESI DEGILDIR (Bolum 21).",
            "  Bir uzmana danisilmalidir.",
            "",
            "─" * 66,
            f"  Kapanmis islem      : {self.n}",
            f"  Brut kazanc         : {self.gross_profit:>12,.2f} USD",
            f"  Brut kayip          : {self.gross_loss:>12,.2f} USD",
            f"  NET                 : {self.net_pnl:>12,.2f} USD",
        ]
        if self.net_pnl_chf is not None:
            lines.append(f"  NET (CHF)           : {self.net_pnl_chf:>12,.2f} CHF")
        else:
            lines.append("  NET (CHF)           : hesaplanamadi — kur kaydi eksik")

        lines += [
            f"  Odenen spread       : {self.total_spread:>12,.2f} USD",
            "",
            "  SINIFLANDIRMA ICIN ILGILI OLABILECEK VERILER (Bolum 21.2):",
            f"    islem sayisi          : {self.n}",
            f"    ortalama tutma suresi : {self.mean_holding_days:.1f} gun",
            f"    kaldirac kullanildi mi: {'EVET' if self.used_leverage else 'hayir'}",
            "",
            "    Isvicre'de ozel yatirimcinin sermaye kazanci genelde vergiden",
            "    muaftir; ancak cok aktif, kaldiracli, kisa vadeli islem yapanlar",
            "    'gewerbsmassiger Wertschriftenhandler' sayilabilir. Bu bir HUKUK",
            "    sorusudur — sistem karar veremez, yalnizca veriyi sunar.",
        ]

        if self.missing_fx:
            lines += [
                "",
                f"  UYARI: {self.missing_fx} islemde CHF kuru KAYITLI DEGIL.",
                "  Kur, islem aninda kaydedilmelidir (Bolum 21.3); sonradan",
                "  tahmin edilen kur beyanda savunulabilir degildir.",
            ]

        lines.append("═" * 66)
        return "\n".join(lines)


def build_report(session, year: int, environment: str = "live") -> TaxReport:  # noqa: ANN001
    """Islem defterinden yillik vergi raporu kurar.

    Args:
        environment: yalnizca bu ortamdaki islemler. Varsayilan `live` —
            paper ve demo islemleri vergiye tabi DEGILDIR ve rapora
            girmeleri beyani yanlis yapardi.
    """
    from sqlalchemy import select

    from src.db.models import Trade
    from src.utils.timeutils import UTC

    # Vergi yili Europe/Zurich yerel saatine gore kesilir (CSV/rapor da
    # Zurich saatiyle gosterir). Zurich gece yarisi (DST'yi zoneinfo
    # halleder) UTC'ye cevrilip DB ile karsilastirilir.
    start = datetime(year, 1, 1, tzinfo=DISPLAY_TZ).astimezone(UTC)
    end = datetime(year + 1, 1, 1, tzinfo=DISPLAY_TZ).astimezone(UTC)

    trades = session.execute(
        select(Trade).where(
            Trade.timestamp_close.is_not(None),
            Trade.timestamp_close >= start,
            Trade.timestamp_close < end,
            Trade.environment == environment,
        )
    ).scalars().all()

    report = TaxReport(year=year)
    for trade in trades:
        holding = 0.0
        if trade.holding_period_seconds:
            holding = trade.holding_period_seconds / 86400
        report.rows.append(
            TaxRow(
                opened=trade.timestamp_open,
                closed=trade.timestamp_close,
                ticker=trade.ticker,
                direction=trade.direction.value if hasattr(trade.direction, "value") else str(trade.direction),
                size=trade.size,
                entry_price=trade.entry_price,
                exit_price=trade.exit_price or 0.0,
                currency=trade.currency or "USD",
                pnl=trade.pnl_usd or 0.0,
                spread=trade.realized_spread_usd or 0.0,
                chf_rate_open=trade.chf_rate_open,
                chf_rate_close=trade.chf_rate_close,
                holding_days=holding,
                leverage_used=trade.leverage_used or 1.0,
                environment=trade.environment,
            )
        )
    return report


def backfill_fx_rates(session, dry_run: bool = True) -> tuple[int, int]:  # noqa: ANN001
    """Kur kaydi eksik islemleri tarihsel kurla doldurur.

    DIKKAT: bu bir TELAFI islemidir, normal yol degil. Kur ISLEM ANINDA
    kaydedilmelidir; burada doldurulan degerler gunluk cozunurluktedir
    ve rapor bunu isaretlemez (sema'da kaynak/provenans alani yok; acilis
    kuru kayitli, kapanis kuru doldurulmus satirlar karisik kaynakli olur)
    — bu yuzden `dry_run` varsayilan olarak
    True'dur ve kullanan kisi ne yaptigini bilerek kapatmalidir.

    Returns:
        (doldurulabilecek, doldurulan)
    """
    from sqlalchemy import select

    from src.data.fx import FxRates
    from src.db.models import Trade

    missing = session.execute(
        select(Trade).where(
            Trade.timestamp_close.is_not(None),
            Trade.chf_rate_close.is_(None),
        )
    ).scalars().all()

    if not missing:
        return 0, 0

    fx = FxRates()
    filled = 0
    for trade in missing:
        # Kur tarihi Zurich yerel gunune gore secilir (vergi yili siniri ve
        # gosterim ile ayni saat dilimi); UTC tarihi gece yarisi civarinda
        # bir gun kayar (UTCDateTime sutunu aware UTC dondurur).
        ccy = trade.currency or "USD"
        open_day = ensure_utc(trade.timestamp_open).astimezone(DISPLAY_TZ).date()
        close_day = ensure_utc(trade.timestamp_close).astimezone(DISPLAY_TZ).date()
        open_rate = fx.get(open_day, ccy, "CHF")
        close_rate = fx.get(close_day, ccy, "CHF")
        if open_rate is None or close_rate is None:
            continue
        if not dry_run:
            # Islem aninda kaydedilmis kur asla ezilmez; yalniz eksikler dolar.
            if trade.chf_rate_open is None:
                trade.chf_rate_open = open_rate.rate
            if trade.chf_rate_close is None:
                trade.chf_rate_close = close_rate.rate
        filled += 1

    return len(missing), filled
