"""Capital.com WebSocket TASIMA katmani — `MarketStream`in eksik yarisi.

NEDEN VAR: `stream.py` mesaj mantiginin tamamini icerir (ayristirma,
onbellek, nabiz, abonelik muhasebesi) ama SOKETI ACAN hicbir sey
yoktu. Modul yazilmis, orkestratore hic baglanmamisti. Sonucu sessiz
ve pahaliydi:

    Risk motoru "veri 5 saniyeden eskiyse islem yok" kapisini
    uyguluyor, o kapiyi besleyen nabiz ise yalnizca 300 saniyede bir
    calisan TARAMA sirasinda atiyordu. Yani kapi yapisal olarak
    kapaliydi. Canlida olculdu: 295 red gerekcesinin 185'i
    "veri N sn eski > 5 sn" — akis hic baglanmadigi icin.

Bu dosya o bosluğu doldurur: soketi acar, abone olur, gelen mesajlari
`MarketStream.handle_message`e pompalar, ping atar, kopmada yeniden
baglanir.

THREAD SOZLESMESI — TEK YAZAN:
  Sokete YALNIZCA arka plan thread'i dokunur. Ana dongu izleme
  listesini degistirdiginde soket uzerinden abone olmaz; yalnizca
  ISTENEN durumu birakir ve arka plan thread'i onu uygular. Iki
  thread'in ayni sokete yazmasi, WS cerceve siniri bozulmasi
  seklinde ve ancak yuk altinda ortaya cikan bir hata uretirdi.

BAGLANTI KOPMASI OLUMCUL DEGILDIR:
  Kopma ana donguye exception olarak sizmaz — sizsaydi rutin bir ag
  hiccup'i tum sistemi kill switch'e goturebilirdi (2026-09-06'da
  tam olarak bu yasandi). Kopma sayilir, geri cekilmeli olarak
  yeniden denenir ve `MarketStream` durumuna islenir. Veri akmiyorsa
  islem zaten acilmaz: bayat veri kapisi bunu KENDI basina yakalar.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from typing import Any

from src.config.loader import CAPITAL_WS_URL
from src.data.stream import MarketStream
from src.utils.timeutils import now_utc

log = logging.getLogger(__name__)

# Yeniden baglanma geri cekilmesi: 1, 2, 4, 8, 16, 30, 30, ... saniye.
# Tavan var cunku sinirsiz buyume, piyasa acilirken akisi dakikalarca
# kapali birakirdi.
RECONNECT_BACKOFF_START = 1.0
RECONNECT_BACKOFF_MAX = 30.0

# `recv` bu surede bir doner ki thread durdurma bayragini ve ping
# zamanini kontrol edebilsin. Mesaj beklemek icin bloke kalmak,
# kapanmayi bu sure kadar geciktirmek anlamina gelirdi.
RECV_TIMEOUT_SECONDS = 1.0


class CapitalStreamClient:
    """`MarketStream`i gercek bir Capital.com soketine baglar.

    `connect_fn` disaridan enjekte edilir: testler gercek soket
    acmadan tum baglanma/abonelik/yeniden baglanma mantigini
    dogrulayabilsin diye. Uretimde varsayilan `websockets` senkron
    istemcisidir — `stream.py`nin "async degil, tek arka plan
    thread'i" karari burada da korunur.
    """

    def __init__(
        self,
        stream: MarketStream,
        session_provider: Callable[[], Any],
        url: str = CAPITAL_WS_URL,
        connect_fn: Callable[[str], Any] | None = None,
    ) -> None:
        self.stream = stream
        self.session_provider = session_provider
        self.url = url
        self._connect_fn = connect_fn or _default_connect

        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

        # ISTENEN abonelik durumu. Ana dongu buraya yazar, soket
        # thread'i buradan okur — soketin kendisine dokunmadan.
        self._lock = threading.Lock()
        self._desired: list[str] = []
        self._pinned: set[str] = set()
        self._dirty = False

    # ------------------------------------------------------------------
    # Yasam dongusu
    # ------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        # daemon: surec kapanirken bu thread onu bekletmesin. Akisin
        # temiz kapanmasi guzeldir ama kapanmayi ENGELLEMESI degil.
        self._thread = threading.Thread(target=self._run, name="capital-ws", daemon=True)
        self._thread.start()
        log.info("WS istemcisi baslatildi")

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._thread = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ------------------------------------------------------------------
    # Izleme listesi (ANA DONGUDEN cagrilir)
    # ------------------------------------------------------------------

    def set_watchlist(self, epics: list[str], pinned: set[str] | None = None) -> None:
        """Istenen abonelik listesini birakir; uygulamayi soket thread'i yapar.

        Burada soket kullanilmaz. Ana dongu bu metodu tarama sonunda
        cagirir ve hemen devam eder; agin yavas olmasi taramayi
        bekletmez.
        """
        with self._lock:
            self._desired = list(epics)
            self._pinned = set(pinned or set())
            self._dirty = True

    # ------------------------------------------------------------------
    # Soket thread'i
    # ------------------------------------------------------------------

    def _run(self) -> None:
        backoff = RECONNECT_BACKOFF_START
        while not self._stop.is_set():
            try:
                self._session_once()
                backoff = RECONNECT_BACKOFF_START  # basarili oturum geri cekilmeyi sifirlar
            except Exception as exc:  # noqa: BLE001 — kopma ana donguye SIZMAZ
                self.stream.on_disconnected(f"{type(exc).__name__}: {exc}")
                if self._stop.wait(backoff):
                    break
                backoff = min(backoff * 2, RECONNECT_BACKOFF_MAX)

    def _session_once(self) -> None:
        """Tek bir WS oturumu: bagla -> abone ol -> pompala."""
        session = self.session_provider()
        if session is None:
            raise RuntimeError("broker oturumu yok — WS icin CST/token gerekli")

        with self._connect_fn(self.url) as socket:
            # Abonelik ONCE kurulur, "bagli" ilani SONRA: ters sirada
            # her baglanma logu "0 abonelik" yaziyordu ve durum ekrani
            # akisi hicbir sey izlemiyormus gibi gosteriyordu.
            #
            # Yeni oturumda abonelikler SIFIRDAN kurulur: soket tarafi
            # onceki oturumu hatirlamaz. `SubscriptionManager` istenen
            # listeyi korudugu icin acik pozisyonlu semboller geri gelir.
            self._resubscribe_all(socket, session)
            self.stream.on_connected()

            while not self._stop.is_set():
                self._apply_watchlist_changes(socket, session)
                self._ping_if_due(socket, session)

                try:
                    raw = socket.recv(timeout=RECV_TIMEOUT_SECONDS)
                except TimeoutError:
                    continue  # mesaj yok; bayrak ve ping kontrolune don
                self.stream.handle_message(raw)

            self.stream.on_closed()

    # ------------------------------------------------------------------
    # Protokol
    # ------------------------------------------------------------------

    def _send(self, socket: Any, session: Any, destination: str, payload: dict | None = None) -> None:
        message: dict[str, Any] = {
            "destination": destination,
            "correlationId": str(int(now_utc().timestamp() * 1000)),
            "cst": session.cst,
            "securityToken": session.security_token,
        }
        if payload:
            message["payload"] = payload
        socket.send(json.dumps(message))

    def _resubscribe_all(self, socket: Any, session: Any) -> None:
        with self._lock:
            desired, pinned = list(self._desired), set(self._pinned)
            self._dirty = False

        # Muhasebeyi SubscriptionManager yapar (40 sert limiti ve
        # "acik pozisyon dusmez" kurali orada). Burasi yalnizca
        # sonucu tele yazar.
        self.stream.subscriptions.reset_subscriptions()
        self.stream.set_watchlist(desired, pinned)
        epics = sorted(self.stream.state.subscribed)
        if epics:
            self._send(socket, session, "marketData.subscribe", {"epics": epics})
            log.info("WS abonelik kuruldu: %d enstruman", len(epics))

    def _apply_watchlist_changes(self, socket: Any, session: Any) -> None:
        with self._lock:
            if not self._dirty:
                return
            desired, pinned = list(self._desired), set(self._pinned)
            self._dirty = False

        to_add, to_remove = self.stream.set_watchlist(desired, pinned)
        if to_remove:
            self._send(socket, session, "marketData.unsubscribe", {"epics": to_remove})
        if to_add:
            self._send(socket, session, "marketData.subscribe", {"epics": to_add})

    def _ping_if_due(self, socket: Any, session: Any) -> None:
        """WS oturumu 10 dk; 5 dk'da bir ping (Bolum 14.1)."""
        if not self.stream.needs_ping():
            return
        self._send(socket, session, "ping")
        self.stream.mark_ping()


def _default_connect(url: str):  # noqa: ANN202
    """Uretim baglantisi. Import ICERIDE: `websockets` yalnizca gercek
    akis kullanildiginda gerekir, testler ve backtest onsuz kosar."""
    from websockets.sync.client import connect

    return connect(url, open_timeout=10, close_timeout=5)
