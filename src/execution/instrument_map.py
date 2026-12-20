"""Broker enstruman eslemesi — SPESIFIKASYONA EKLENEN MODUL.

Neden var (planda acik nokta 2):
  Bolum 6'daki repo yapisinda yoktu ama sart. Iki gercek:
    1. Capital.com epic'i ticker ile AYNI DEGILDIR ("AAPL" -> epic kodu).
    2. Her ABD hissesinin Capital.com'da CFD'si YOKTUR.

  Bu adim atlanirsa sistem sinyal uretir, emir gonderemez ve bunu ancak
  canlida ogrenir. Evren, brokerin islem gorebilir epic listesiyle
  KESISTIRILMELIDIR (universe.require_tradable_epic).

Ayrica marj orani burada cozulur — risk motorunun iki limitli marj
modeli (bkz. margin_sim) enstruman bazli marj oranina dayanir.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from src.db.session import session_scope
from src.execution.broker_base import Broker, InstrumentInfo
from src.utils.timeutils import now_utc

log = logging.getLogger(__name__)

# Epic bilgisi cok sik degismez; gunde bir yenilemek yeterli.
CACHE_TTL = timedelta(hours=24)


@dataclass
class MappingResult:
    resolved: dict[str, InstrumentInfo]
    unresolved: list[str]

    @property
    def tradable(self) -> set[str]:
        return {t for t, info in self.resolved.items() if info.is_tradable}

    def summary(self) -> str:
        return (
            f"{len(self.resolved)} sembol cozuldu, {len(self.unresolved)} cozulemedi "
            f"(cozulemeyenler sinyal uretemez)"
        )


class InstrumentMap:
    """Ticker <-> epic eslemesi, DB onbellekli."""

    def __init__(self, broker: Broker, session=None) -> None:  # noqa: ANN001
        self.broker = broker
        self._db = session
        self._memory: dict[str, InstrumentInfo] = {}
        self._untradable: set[str] = set()
        """Brokerda KARSILIGI OLMADIGI OGRENILEN semboller.

        Olumsuz sonuc da bir bilgidir ve onbelleklenmezse iki bedeli
        olur: (1) her taramada ayni bosuna broker sorgusu, (2) o sembol
        aday listesinde yer isgal eder ve ancak zincirin sonunda
        "kotasyon inf sn eski" diye elenir.

        Olculdu (2026-09-14): gunun TEK strateji sinyali O (Realty
        Income) uzerindeydi ve O Capital.com'da islem gormuyor. Sinyal
        uretildi, aday listesine sabitlendi, sonra kotasyon yoklugundan
        elendi — yani gunun tek firsati islem goremeyen bir sembole
        harcandi ve hicbir yer bunu ONCEDEN sylemedi."""

    # ---- okuma ----

    def get(self, ticker: str) -> InstrumentInfo | None:
        if ticker in self._memory:
            return self._memory[ticker]
        cached = self._load_from_db(ticker)
        if cached is not None:
            self._memory[ticker] = cached
            return cached
        return None

    def resolve(self, ticker: str, refresh: bool = False) -> InstrumentInfo | None:
        """Epic'i coz: bellek -> DB -> broker araması."""
        if not refresh:
            existing = self.get(ticker)
            if existing is not None:
                return existing

        if not refresh and ticker in self._untradable:
            return None

        info = self.broker.find_instrument(ticker)
        if info is None:
            if ticker not in self._untradable:
                log.info(
                    "%s icin broker enstrumani bulunamadi — bu sembol islem goremez", ticker
                )
            self._untradable.add(ticker)
            return None
        self._untradable.discard(ticker)
        self._memory[ticker] = info
        self._store_in_db(info)
        return info

    def resolve_many(self, tickers: list[str], refresh: bool = False) -> MappingResult:
        resolved: dict[str, InstrumentInfo] = {}
        unresolved: list[str] = []
        for ticker in tickers:
            info = self.resolve(ticker, refresh)
            if info is None:
                unresolved.append(ticker)
            else:
                resolved[ticker] = info
        return MappingResult(resolved, unresolved)

    @property
    def known_untradable(self) -> set[str]:
        """Brokerda karsiligi OLMADIGI OGRENILEN semboller.

        Bilinmeyen sembol bu kumede DEGILDIR — ayrim kasitli. Cagiran
        taraf "bilmedigimi ele" derse, soguk onbellekte HER SEYI eler
        ve sistemi tamamen durdurur. Yalnizca OGRENILMIS olumsuzluk
        filtrelenir.
        """
        return set(self._untradable)

    def epic_for(self, ticker: str) -> str | None:
        info = self.get(ticker) or self.resolve(ticker)
        return info.epic if info else None

    def margin_rate_for(self, ticker: str, default: float = 0.20) -> float:
        """Enstruman marj orani.

        Bilinmiyorsa MUHAFAZAKAR varsayilan doner (daha yuksek marj
        gereksinimi = daha kucuk pozisyon). "Bilmiyorum" durumunda risk
        almamak varsayilan davranistir.
        """
        info = self.get(ticker)
        return info.margin_rate if info else default

    def lot_constraints(self, ticker: str) -> tuple[float, float]:
        """(min_deal_size, deal_size_step). Bilinmiyorsa (0, 0) = kisit yok."""
        info = self.get(ticker)
        return (info.min_deal_size, info.deal_size_step) if info else (0.0, 0.0)

    # ---- DB onbellegi ----

    def _load_from_db(self, ticker: str) -> InstrumentInfo | None:
        """KALICI onbellekten okur — broker sorgusundan ONCE.

        Yazma tarafiyla ayni sebeple kendi kisa omurlu oturumunu acar:
        orkestrator `InstrumentMap`e oturum gecmiyor ve gecmemeli.
        """
        if self._db is not None:
            return self._read(self._db, ticker, self.broker.name)
        try:
            with session_scope() as session:
                return self._read(session, ticker, self.broker.name)
        except Exception as exc:  # noqa: BLE001 — onbellek okunamazsa brokere sorulur
            log.debug("%s enstrumani onbellekten okunamadi: %s", ticker, exc)
            return None

    @staticmethod
    def _read(db, ticker: str, broker_name: str) -> InstrumentInfo | None:  # noqa: ANN001
        from src.db.models import Instrument, Symbol

        row = (
            db.query(Instrument)
            .join(Symbol, Instrument.symbol_id == Symbol.id)
            .filter(Symbol.ticker == ticker, Instrument.broker == broker_name)
            .one_or_none()
        )
        if row is None:
            return None
        if (now_utc() - row.refreshed_at) > CACHE_TTL:
            return None
        return InstrumentInfo(
            epic=row.epic, ticker=ticker, name=row.instrument_name or ticker,
            margin_rate=row.margin_rate, min_deal_size=row.min_deal_size,
            deal_size_step=row.deal_size_step, currency=row.currency,
            is_tradable=row.is_tradable,
        )

    def _store_in_db(self, info: InstrumentInfo) -> None:
        """Cozumu KALICI onbellege yazar.

        ONCEDEN OLU KODDU: `self._db` yalnizca disaridan oturum
        gecilirse dolar ve orkestrator `InstrumentMap(self.broker)`
        diyor — yani oturum HIC gecilmiyordu. Sonucu olculdu
        (2026-09-14): `instruments` tablosu bombostu ve her yeniden
        baslatma her sembol icin brokere yeniden soruyordu.
        Bu, 195 sembolde katlanilirdi; evren 650'ye cikinca sistem
        acilista dakikalarca broker sorgusuyla mesgul olurdu.

        Oturum verilmemisse KENDI KISA OMURLU oturumunu acar —
        `PositionStore` ile ayni sozlesme. Uzun omurlu bir oturumu
        surecte tutmak bayat baglanti riski demektir.
        """
        if self._db is not None:
            self._write(self._db, info, self.broker.name)
            return
        try:
            with session_scope() as session:
                self._write(session, info, self.broker.name)
        except Exception as exc:  # noqa: BLE001 — onbellek yazamamak islemi durdurmaz
            log.debug("%s enstrumani onbellege yazilamadi: %s", info.ticker, exc)

    @staticmethod
    def _write(db, info: InstrumentInfo, broker_name: str) -> None:  # noqa: ANN001
        from src.db.models import Instrument, Symbol

        self_db = db
        symbol = self_db.query(Symbol).filter(Symbol.ticker == info.ticker).one_or_none()
        if symbol is None:
            symbol = Symbol(ticker=info.ticker, name=info.name)
            self_db.add(symbol)
            self_db.flush()

        row = (
            self_db.query(Instrument)
            .filter(Instrument.symbol_id == symbol.id, Instrument.broker == broker_name)
            .one_or_none()
        )
        values = {
            "epic": info.epic, "instrument_name": info.name, "margin_rate": info.margin_rate,
            "min_deal_size": info.min_deal_size, "deal_size_step": info.deal_size_step,
            "currency": info.currency, "is_tradable": info.is_tradable,
            "refreshed_at": now_utc(),
        }
        if row is None:
            self_db.add(Instrument(symbol_id=symbol.id, broker=broker_name, **values))
        else:
            for k, v in values.items():
                setattr(row, k, v)
        self_db.flush()
