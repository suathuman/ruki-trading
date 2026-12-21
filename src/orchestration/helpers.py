"""Saf yardimci metotlar (tasima: davranis degisikligi yok)."""

from __future__ import annotations

import logging
from datetime import date, datetime

from src.core.types import Direction, MarketContext, Signal
from src.monitoring.metrics import REGISTRY
from src.strategies.base import Strategy
from src.utils.timeutils import to_market

log = logging.getLogger("ruki")


class HelpersMixin:
    """Saf yardimci metotlar (tasima: davranis degisikligi yok)."""

    @staticmethod
    def _signal_day(now: datetime) -> date:
        """Gunluk sinyal kapisinin gunu: ET islem gunu (UTC takvim gunu DEGIL).

        UTC kullanmak sayaci 19:00/20:00 ET'de (UTC gece yarisi) sifirlardi.
        """
        return to_market(now).date()

    def _due(self, last: datetime | None, interval_seconds: float, now: datetime) -> bool:
        return last is None or (now - last).total_seconds() >= interval_seconds

    def _strategy_interest(self, contexts: dict[str, MarketContext]) -> set[str]:
        """Acik stratejilerin SINYAL URETTIGI semboller.

        Tarayicinin skor siralamasi bu sembolleri dusurmemeli — bir
        strateji ona bakip "evet" demisse, onu izleme listesinden
        cikarmak sistemi kendi sinyaline kor yapar.

        Strateji patlarsa o sembol ATLANIR, tarama durmaz: tek bir
        bozuk strateji tum aday secimini dusuremez.
        """
        interest: set[str] = set()
        for ticker, ctx in contexts.items():
            for strategy in self.strategies:
                try:
                    if strategy.evaluate(ctx) is not None:
                        interest.add(ticker)
                        break
                except Exception:  # noqa: BLE001
                    log.debug("%s ilgi taramasinda patladi (%s)", strategy.name, ticker)
        return interest

    def _quote_age(self, ticker: str, now: datetime) -> float | None:
        """O SEMBOLUN son kotasyonunun yasi (sn).

        ONCEKI HALI VE NEDEN YANLISTI: burasi `self.feed.silence_seconds()`
        okuyordu — sembolden bagimsiz, GENEL bir nabiz. O nabiz ise
        yalnizca `_build_context` icinde, yani 300 saniyede bir calisan
        taramada atiyordu. Kapi 5 saniye istiyordu; yani kapi yapisal
        olarak kapaliydi ve canlida 185 sinyali tek basina eledi.

        UC DURUM, UC FARKLI ANLAM — ve ikisi kolayca karistirilir:

          akis yok            -> None. Kapi UYGULANMAZ. Mock broker ve
                                 backtest boyledir: fiyat deterministik
                                 beslenir, tazelik diye bir kavram yok.

          akis var, kotasyon
          gelmemis            -> `inf`. Kapi KAPANIR. "Bilmiyorum" ile
                                 "taze" ayni sey degildir; None donmek
                                 kapiyi sessizce acardi ve sistem
                                 fiyatini hic gormedigi bir sembolde
                                 islem acardi.

          akis var, kotasyon
          var                 -> gercek yas.
        """
        if self.stream is None:
            return None

        # Onbellek EPIC ile anahtarlanir (WS mesajlari epic tasir).
        epic = self.instruments.epic_for(ticker) or ticker
        age = self.stream.cache.age_seconds(epic, now)
        return float("inf") if age is None else age

    def _safe_eval(self, strategy: Strategy, ctx: MarketContext) -> Signal | None:
        try:
            return strategy.evaluate(ctx)
        except Exception:  # noqa: BLE001 — bir strateji tum sistemi dusurmez
            log.exception("%s stratejisi patladi (%s)", strategy.name, ctx.ticker)
            REGISTRY.increment("strategy_errors")
            return None

    @staticmethod
    def _trailed_stop(position, signal, price: float, atr: float) -> float | None:  # noqa: ANN001
        """Yeni stop seviyesi; ilerleme yoksa None.

        Backtest motoruyla AYNI formul (src/backtest/engine.py).
        Iki ayri formul yazmak, iki ayri sistem yazmaktir.
        """
        current = float(position.stop or 0.0)
        if signal.direction is Direction.LONG:
            candidate = price - signal.trail_atr * atr
            return candidate if candidate > current else None
        candidate = price + signal.trail_atr * atr
        if current <= 0:
            return candidate
        return candidate if candidate < current else None
