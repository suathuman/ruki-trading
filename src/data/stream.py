"""Dar takip — Bolum 7.1'in KATMAN 2'si (Capital.com WebSocket).

    KATMAN 2 — DAR TAKIP
      Kaynak: Capital.com WebSocket
      Kapsam: 40 enstruman (SERT LIMIT)
      Frekans: canli akis
      Cikti: sinyal + emir

TASARIM KARARI — NEDEN ASENKRON DEGIL:
  Sistem 2 OCPU'lu bir sunucuda (Bolum 5.2) 40 enstruman izler. Bu yuk
  icin bir arka plan thread'i yeterlidir ve tum sistemi async'e
  cevirmenin karmasikligini getirmez. Risk motoru, strateji katmani ve
  backtest senkron kalir — Bolum 9.3'un "ayni kod her yerde" sozlesmesi
  bunu gerektirir.

UC SERT KISIT (Bolum 14.1):
  1. Maksimum 40 enstruman abonelik  -> SubscriptionManager
  2. WS oturumu 10 dakika            -> ping keepalive
  3. Oturum acma 1/saniye            -> paylasimli bootstrap kapisi

BAYAT VERI (Bolum 7.6):
  Her tick'in yasi olculur. 5 saniyeden eski veri o sembolde ISLEM
  YAPTIRMAZ; besleme tamamen sessizlestiyse kill switch tetiklenir
  (Bolum 11.7). "Muhtemelen hala gecerlidir" diye bir kod yolu yoktur.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from src.core.types import Quote
from src.data.quality import FeedHeartbeat
from src.execution.capital_com import SubscriptionManager, WebSocketKeepAlive
from src.utils.timeutils import UTC, now_utc

log = logging.getLogger(__name__)


@dataclass
class StreamState:
    """Akisin anlik durumu — izleme ve tani icin."""

    connected: bool = False
    subscribed: set[str] = field(default_factory=set)
    messages_received: int = 0
    quotes_applied: int = 0
    reconnects: int = 0
    last_error: str | None = None
    connected_at: datetime | None = None

    @property
    def uptime_seconds(self) -> float:
        if self.connected_at is None:
            return 0.0
        return (now_utc() - self.connected_at).total_seconds()


class QuoteCache:
    """Sembol basina son kotasyon ve YASI.

    Thread-safe: akis arka planda yazar, ana dongu okur.
    """

    def __init__(self, max_staleness_seconds: float = 5.0) -> None:
        self.max_staleness_seconds = max_staleness_seconds
        self._quotes: dict[str, Quote] = {}
        self._lock = threading.Lock()

    def put(self, quote: Quote) -> None:
        with self._lock:
            self._quotes[quote.ticker] = quote

    def get(self, ticker: str) -> Quote | None:
        with self._lock:
            return self._quotes.get(ticker)

    def get_fresh(self, ticker: str, reference: datetime | None = None) -> Quote | None:
        """Yalnizca TAZE kotasyon dondurur.

        Bolum 7.6: bayat veri (>5 sn) ile islem yapilmaz. Bu metod
        "muhtemelen hala gecerlidir" demez — eski kotasyonu None sayar.
        """
        quote = self.get(ticker)
        if quote is None:
            return None
        age = ((reference or now_utc()) - quote.ts).total_seconds()
        return quote if age <= self.max_staleness_seconds else None

    def age_seconds(self, ticker: str, reference: datetime | None = None) -> float | None:
        quote = self.get(ticker)
        if quote is None:
            return None
        return ((reference or now_utc()) - quote.ts).total_seconds()

    def stale_tickers(self, reference: datetime | None = None) -> list[str]:
        with self._lock:
            items = list(self._quotes.items())
        ref = reference or now_utc()
        return [
            ticker for ticker, quote in items
            if (ref - quote.ts).total_seconds() > self.max_staleness_seconds
        ]

    def __len__(self) -> int:
        with self._lock:
            return len(self._quotes)


def parse_quote(payload: dict) -> Quote | None:
    """Capital.com WS mesajini `Quote`a cevirir.

    Beklenen bicim (`OHLCMarketData` / `quote` destination):
        {"payload": {"epic": "...", "bid": 1.0, "ofr": 1.1, "timestamp": 1699...}}

    Eksik veya bozuk mesaj None doner — kismi bir kotasyonla islem
    yapmak, bayat veriyle islem yapmaktan farksizdir.
    """
    body = payload.get("payload") or payload
    epic = body.get("epic")
    bid = body.get("bid")
    ask = body.get("ofr", body.get("offer", body.get("ask")))
    if not epic or bid is None or ask is None:
        return None

    stamp = body.get("timestamp")
    ts = now_utc()
    if isinstance(stamp, (int, float)):
        # Capital.com milisaniye epoch gonderir.
        try:
            ts = datetime.fromtimestamp(stamp / 1000.0, tz=UTC)
        except (ValueError, OSError):
            pass

    try:
        return Quote(ticker=str(epic), bid=float(bid), ask=float(ask), ts=ts)
    except (TypeError, ValueError):
        return None


class MarketStream:
    """Capital.com WebSocket dar takip akisi.

    Baglanti yonetimi disaridan enjekte edilir (`connect_fn`) ki testler
    gercek soket acmadan tum mantigi dogrulayabilsin.
    """

    def __init__(
        self,
        subscription_manager: SubscriptionManager | None = None,
        max_staleness_seconds: float = 5.0,
        on_quote: Callable[[Quote], None] | None = None,
        on_disconnect: Callable[[str], None] | None = None,
    ) -> None:
        self.subscriptions = subscription_manager or SubscriptionManager()
        self.cache = QuoteCache(max_staleness_seconds)
        self.keepalive = WebSocketKeepAlive()
        self.heartbeat = FeedHeartbeat(
            "capital_ws", max_silence_seconds=max_staleness_seconds * 12
        )
        self.state = StreamState()
        self._on_quote = on_quote
        self._on_disconnect = on_disconnect
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Abonelik
    # ------------------------------------------------------------------

    def set_watchlist(self, epics: list[str], pinned: set[str] | None = None) -> tuple[list[str], list[str]]:
        """Aday listesini abonelige cevirir.

        Args:
            epics: skor sirali aday listesi (en iyi once).
            pinned: acik pozisyonlu semboller — Bolum 7.1'e gore
                listeden ASLA dusmezler.

        Returns:
            (abone olunacaklar, abonelikten cikilacaklar)
        """
        for epic in pinned or set():
            self.subscriptions.pin(epic)

        to_add, to_remove = self.subscriptions.reconcile(epics)
        with self._lock:
            self.state.subscribed = self.subscriptions.subscribed

        if to_add or to_remove:
            log.info(
                "abonelik: +%d -%d (toplam %d/%d)",
                len(to_add), len(to_remove),
                len(self.state.subscribed), self.subscriptions.max_subscriptions,
            )
        return to_add, to_remove

    def release(self, epic: str) -> None:
        """Pozisyon kapandi — sembol artik sabitlenmis degil."""
        self.subscriptions.unpin(epic)

    # ------------------------------------------------------------------
    # Mesaj isleme
    # ------------------------------------------------------------------

    def handle_message(self, raw: str | dict) -> Quote | None:
        """Gelen WS mesajini isler.

        Bozuk mesaj akisi DURDURMAZ; sayilir ve atlanir. Tek bir bozuk
        paket yuzunden 40 enstrumanin akisini kesmek, hatanin kendisinden
        pahaliya patlar.
        """
        with self._lock:
            self.state.messages_received += 1

        try:
            payload = json.loads(raw) if isinstance(raw, str) else raw
        except (json.JSONDecodeError, TypeError):
            log.debug("bozuk WS mesaji atlandi")
            return None

        if not isinstance(payload, dict):
            return None

        # Ping yaniti veya kontrol mesaji — nabzi tazeler, kotasyon degil.
        destination = payload.get("destination")
        if destination in ("ping", "pong"):
            self.heartbeat.beat()
            return None

        quote = parse_quote(payload)
        if quote is None:
            return None

        self.cache.put(quote)
        self.heartbeat.beat(quote.ts)
        with self._lock:
            self.state.quotes_applied += 1

        if self._on_quote:
            try:
                self._on_quote(quote)
            except Exception:  # noqa: BLE001 — geri cagrim hatasi akisi kesmez
                log.exception("kotasyon geri cagrimi basarisiz: %s", quote.ticker)
        return quote

    # ------------------------------------------------------------------
    # Saglik
    # ------------------------------------------------------------------

    def needs_ping(self, reference: datetime | None = None) -> bool:
        """WS oturumu 10 dk; ping 5 dk'da bir (Bolum 14.1)."""
        return self.keepalive.due(reference)

    def mark_ping(self, reference: datetime | None = None) -> None:
        self.keepalive.mark(reference)

    def is_alive(self, reference: datetime | None = None) -> bool:
        """Besleme canli mi. False ise kill switch adayidir (Bolum 11.7)."""
        return self.heartbeat.is_alive(reference)

    def silence_seconds(self, reference: datetime | None = None) -> float:
        return self.heartbeat.silence_seconds(reference)

    def on_connected(self) -> None:
        with self._lock:
            self.state.connected = True
            self.state.connected_at = now_utc()
            self.state.last_error = None
        self.heartbeat.beat()
        self.keepalive.mark()
        log.info("WS baglandi (%d abonelik)", len(self.state.subscribed))

    def on_disconnected(self, reason: str) -> None:
        """Baglanti koptu.

        Abonelikler KORUNUR: yeniden baglaninca ayni liste kurulur ve
        acik pozisyonlu semboller (pinned) kaybolmaz.
        """
        with self._lock:
            self.state.connected = False
            self.state.last_error = reason
            self.state.reconnects += 1
        log.warning("WS koptu: %s (yeniden baglanma #%d)", reason, self.state.reconnects)

        if self._on_disconnect:
            try:
                self._on_disconnect(reason)
            except Exception:  # noqa: BLE001
                log.exception("kopma geri cagrimi basarisiz")

    def on_closed(self) -> None:
        """KASITLI kapanis — kopma DEGIL.

        Ayri tutulmasinin sebebi tani: normal her kapanis `reconnects`
        sayacini artirip UYARI basarsa, sayac "bu oturumda ag ne kadar
        sorunluydu" sorusunu cevaplamayi birakir ve gercek kopmalar
        rutin gurultunun icinde kaybolur.
        """
        with self._lock:
            self.state.connected = False
        log.info("WS kapatildi (kasitli)")

    def status(self) -> dict:
        return {
            "connected": self.state.connected,
            "subscribed": len(self.state.subscribed),
            "limit": self.subscriptions.max_subscriptions,
            "messages": self.state.messages_received,
            "quotes": self.state.quotes_applied,
            "reconnects": self.state.reconnects,
            "cached_quotes": len(self.cache),
            "stale": len(self.cache.stale_tickers()),
            "silence_seconds": round(self.silence_seconds(), 1),
            "uptime_seconds": round(self.state.uptime_seconds, 1),
            "last_error": self.state.last_error,
        }
