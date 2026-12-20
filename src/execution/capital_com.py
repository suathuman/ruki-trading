"""Capital.com broker istemcisi (Bolum 14).

API kisitlari ve kodda karsiliklari (Bolum 14.1):

| Kisit                     | Deger          | Kodda                        |
|---------------------------|----------------|------------------------------|
| REST istek hizi           | 10/saniye      | TokenBucket(general)         |
| Pozisyon acma             | 1 / 0.1 saniye | TokenBucket(position)        |
| POST /session             | 1/saniye       | session_gate (paylasimli)    |
| WebSocket enstruman       | Maks 40        | SubscriptionManager          |
| WebSocket oturumu         | 10 dk          | ping keepalive dongusu       |
| REST oturumu              | 10 dk hareketsizlik | proaktif token yenileme |
| API anahtari              | Once 2FA       | kurulum adimi                |

EN KRITIK GUVENLIK NOKTASI (Bolum 14.1 / 20.2):
Ayni API anahtari hem demo hem canlida calisir; hangi HOSTA kimlik
dogruladigin hangi hesabi gordugunu belirler. Yanlis host = GERCEK
PARAYLA TEST. Bu yuzden host, `Environment` degerinden TURETILIR ve
istemci disaridan serbest URL kabul ETMEZ.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from src.config.loader import CAPITAL_HOSTS, CAPITAL_WS_URL
from src.config.schema import Environment
from src.core.types import Direction, Quote
from src.execution.broker_base import (
    ClosedTrade,
    AccountSnapshot,
    Broker,
    BrokerError,
    OrderNotSent,
    BrokerOrder,
    BrokerPosition,
    InstrumentInfo,
    OrderRequest,
    OrderResult,
    OrderStatus,
    OrderType,
)
from src.execution.venue_hours import parse_opening_hours
from src.execution.rate_limit import CapitalRateLimits
from src.utils.timeutils import UTC, now_utc

log = logging.getLogger(__name__)

# Bu durumlar KALICI olarak islem disidir. CLOSED burada YOKTUR:
# piyasa her aksam kapanir ve bu enstrumani diskalifiye etmez.
PERMANENTLY_UNTRADEABLE = frozenset({"SUSPENDED", "DELISTED", "OFFLINE"})

# Oturum 10 dk hareketsizlikte duser; 2 dk once proaktif yeniliyoruz.
SESSION_TTL = timedelta(minutes=10)
SESSION_REFRESH_MARGIN = timedelta(minutes=2)
WS_PING_INTERVAL = timedelta(minutes=5)  # 10 dk limitinin yarisi


@dataclass
class CapitalSession:
    """CST + X-SECURITY-TOKEN cifti ve gecerlilik takibi."""

    cst: str
    security_token: str
    created_at: datetime
    last_used_at: datetime
    account_id: str | None = None
    currency: str | None = None

    def touch(self) -> None:
        self.last_used_at = now_utc()

    def needs_refresh(self, reference: datetime | None = None) -> bool:
        """Hareketsizlik suresi dolmak uzere mi?

        Reaktif degil PROAKTIF yenileme: oturumun dustugunu emir
        gonderirken ogrenmek, emri kaybetmek demektir.
        """
        ref = reference or now_utc()
        return (ref - self.last_used_at) > (SESSION_TTL - SESSION_REFRESH_MARGIN)

    def is_expired(self, reference: datetime | None = None) -> bool:
        ref = reference or now_utc()
        return (ref - self.last_used_at) > SESSION_TTL

    def headers(self) -> dict[str, str]:
        return {"CST": self.cst, "X-SECURITY-TOKEN": self.security_token}


class CapitalComBroker(Broker):
    """Capital.com REST istemcisi."""

    name = "capital_com"

    def __init__(
        self,
        environment: Environment,
        api_key: str,
        identifier: str,
        password: str,
        session=None,  # noqa: ANN001 — requests.Session enjeksiyonu (test)
        limits: CapitalRateLimits | None = None,
    ) -> None:
        # --- HOST TURETME: serbest URL KABUL EDILMEZ ---
        if environment not in CAPITAL_HOSTS:
            raise ValueError(
                f"{environment.value} ortami Capital.com ile kullanilamaz "
                "(paper ortami brokera baglanmaz)"
            )
        self.environment = environment
        self.base_url = CAPITAL_HOSTS[environment]
        self.ws_url = CAPITAL_WS_URL

        if not api_key or not identifier or not password:
            raise BrokerError(
                "Capital.com kimlik bilgileri eksik. API anahtari uretmek icin "
                "once hesapta 2FA acilmis olmali (Bolum 20.2)."
            )
        self._api_key = api_key
        self._identifier = identifier
        self._password = password

        self._http = session
        self._session: CapitalSession | None = None
        self._session_lock = threading.Lock()
        self.limits = limits or CapitalRateLimits.default(is_demo=environment is Environment.DEMO)
        self._instrument_cache: dict[str, InstrumentInfo] = {}

    # ------------------------------------------------------------------
    # HTTP altyapisi
    # ------------------------------------------------------------------

    def _client(self):  # noqa: ANN202
        if self._http is None:
            import requests

            self._http = requests.Session()
        return self._http

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict | None = None,
        params: dict | None = None,
        authenticated: bool = True,
        limiter=None,  # noqa: ANN001
    ):  # noqa: ANN202
        (limiter or self.limits.general).acquire()

        headers = {"X-CAP-API-KEY": self._api_key, "Content-Type": "application/json"}
        if authenticated:
            session = self._ensure_session()
            headers.update(session.headers())

        resp = self._client().request(
            method, f"{self.base_url}{path}", json=json_body, params=params, headers=headers, timeout=20
        )

        if authenticated and resp.status_code in (401, 403):
            # Oturum dusmus olabilir: bir kere yenile ve tekrar dene.
            log.warning("Capital.com %s %s -> %s, oturum yenileniyor", method, path, resp.status_code)
            self._invalidate_session()
            session = self._ensure_session()
            headers.update(session.headers())
            (limiter or self.limits.general).acquire()
            resp = self._client().request(
                method, f"{self.base_url}{path}", json=json_body, params=params, headers=headers, timeout=20
            )

        if authenticated and self._session is not None:
            self._session.touch()
        return resp

    # ------------------------------------------------------------------
    # Oturum yonetimi
    # ------------------------------------------------------------------

    def _ensure_session(self) -> CapitalSession:
        with self._session_lock:
            if self._session is not None and not self._session.needs_refresh():
                return self._session
            return self._create_session_locked()

    def _create_session_locked(self) -> CapitalSession:
        """POST /session — saniyede 1 kapisiyla korunur.

        Kilit ZATEN tutuluyorken cagrilir; bootstrap kapisi (session_gate)
        birden fazla bilesenin ayni saniyede oturum acmasini engeller.
        """
        self.limits.session_gate.acquire()
        resp = self._client().post(
            f"{self.base_url}/api/v1/session",
            json={"identifier": self._identifier, "password": self._password},
            headers={"X-CAP-API-KEY": self._api_key, "Content-Type": "application/json"},
            timeout=20,
        )
        if resp.status_code != 200:
            raise BrokerError(_session_error(resp, self.base_url))

        cst = resp.headers.get("CST")
        token = resp.headers.get("X-SECURITY-TOKEN")
        if not cst or not token:
            raise BrokerError("oturum yanitinda CST / X-SECURITY-TOKEN yok")

        payload = resp.json() if resp.content else {}
        account = payload.get("currentAccountId")
        currency = (payload.get("accountInfo") or {}).get("currency") or payload.get("currency")

        now = now_utc()
        self._session = CapitalSession(cst, token, now, now, account, currency)
        log.info("Capital.com oturumu acildi (%s, hesap %s)", self.environment.value, account)
        return self._session

    def _invalidate_session(self) -> None:
        with self._session_lock:
            self._session = None

    @property
    def session(self) -> CapitalSession | None:
        return self._session

    def connect(self) -> None:
        self._ensure_session()

    def disconnect(self) -> None:
        if self._session is None:
            return
        try:
            self._request("DELETE", "/api/v1/session")
        except Exception as exc:  # noqa: BLE001
            log.warning("oturum kapatilamadi: %s", exc)
        finally:
            self._invalidate_session()

    def keepalive(self) -> bool:
        """Hareketsizlik zaman asimini onlemek icin hafif bir istek.

        Orkestrator bunu periyodik cagirir; boylece 10 dk sessizlik
        oturumu dusurmez.
        """
        try:
            resp = self._request("GET", "/api/v1/accounts")
            return resp.status_code == 200
        except Exception as exc:  # noqa: BLE001
            log.warning("keepalive basarisiz: %s", exc)
            return False

    # ------------------------------------------------------------------
    # Piyasa verisi
    # ------------------------------------------------------------------

    def get_quote(self, epic: str) -> Quote:
        resp = self._request("GET", f"/api/v1/markets/{epic}")
        if resp.status_code != 200:
            raise BrokerError(f"kotasyon alinamadi {epic} ({resp.status_code})")
        snapshot = (resp.json() or {}).get("snapshot", {})
        bid, ask = snapshot.get("bid"), snapshot.get("offer")
        if bid is None or ask is None:
            raise BrokerError(f"{epic} icin bid/ask yok — islem yapilmaz")
        return Quote(ticker=epic, bid=float(bid), ask=float(ask), ts=now_utc())

    def find_instrument(self, ticker: str) -> InstrumentInfo | None:
        """Ticker -> epic cozumlemesi.

        Bu adim spesifikasyonda yoktu ve atlanmasi "sinyal uretip emir
        gonderememe" olarak ortaya cikardi: Capital.com epic'leri ticker
        ile ayni degildir ve her ABD hissesinin CFD'si yoktur.
        """
        if ticker in self._instrument_cache:
            return self._instrument_cache[ticker]

        resp = self._request("GET", "/api/v1/markets", params={"searchTerm": ticker})
        if resp.status_code != 200:
            log.warning("%s icin market arama basarisiz (%s)", ticker, resp.status_code)
            return None

        markets = (resp.json() or {}).get("markets", []) or []
        info = self._match_market(ticker, markets)
        if info is None:
            return None

        # ARAMA SONUCU YETERSIZDIR. marginFactor, minDealSize ve
        # trailingStopsPreference yalnizca DETAY uc noktasinda gelir;
        # arama sonucunda yoktur. Varsayilanla devam etmek pozisyon
        # boyutunu yanlis hesaplatir (olculdu: minDealSize varsayilani
        # 1.0, gercegi 0.1 — on kat fark).
        info = self._load_details(info)
        self._instrument_cache[ticker] = info
        return info

    def _load_details(self, info: InstrumentInfo) -> InstrumentInfo:
        """Enstrumanin GERCEK islem kurallarini ceker.

        Detay alinamazsa `details_loaded=False` ile geri doner —
        cagiran taraf degerlerin varsayilan oldugunu BILIR. Sessizce
        varsayilanla devam etmek, yanlis boyutta emir gondermektir.
        """
        resp = self._request("GET", f"/api/v1/markets/{info.epic}")
        if resp.status_code != 200:
            log.warning(
                "%s detayi alinamadi (%s) — marj/lot VARSAYILAN kalacak",
                info.epic, resp.status_code,
            )
            return info

        payload = resp.json() or {}
        instrument = payload.get("instrument", {}) or {}
        rules = payload.get("dealingRules", {}) or {}

        def rule(name: str, default: float) -> float:
            entry = rules.get(name) or {}
            try:
                return float(entry.get("value", default))
            except (TypeError, ValueError):
                return default

        margin = instrument.get("marginFactor")
        unit = str(instrument.get("marginFactorUnit", "")).upper()
        margin_rate = info.margin_rate
        if margin is not None:
            try:
                margin_rate = float(margin) / (100.0 if unit == "PERCENTAGE" else 1.0)
            except (TypeError, ValueError):
                pass

        trailing = str(rules.get("trailingStopsPreference", "")).upper()
        hours = parse_opening_hours(instrument.get("openingHours"))

        return replace(
            info,
            margin_rate=margin_rate,
            min_deal_size=rule("minDealSize", info.min_deal_size),
            deal_size_step=rule("minSizeIncrement", info.deal_size_step),
            max_deal_size=rule("maxDealSize", 0.0),
            currency=str(instrument.get("currency") or info.currency),
            broker_trailing_stop=trailing == "AVAILABLE",
            opening_hours=hours if hours.is_known else None,
            details_loaded=True,
        )

    def _match_market(self, ticker: str, markets: list[dict]) -> InstrumentInfo | None:
        """Arama sonuclarindan dogru epic'i secer.

        Eslesme muhafazakar: epic tam olarak ticker ile baslamiyorsa veya
        enstruman tipi hisse degilse SECILMEZ. Yanlis epic'e emir
        gondermek, yanlis enstrumanda pozisyon acmaktir.

        PIYASA DURUMU ESLESMEYI ENGELLEMEZ. Kapali bir piyasa, o
        enstrumanin var olmadigi anlamina gelmez; yalnizca su an islem
        gorulemedigi anlamina gelir. Durum `is_tradable` alaninda
        tasinir ve emir yolunda kontrol edilir.

        Bu ayrim bir hatadan ogrenildi: kapali piyasada esleme
        reddedilince sistem hafta sonu hicbir sembolu cozemiyordu ve
        "AAPL icin CFD bulunamadi" diyordu — oysa AAPL oradaydi.
        """
        upper = ticker.upper().replace("-", ".")
        for market in markets:
            epic = str(market.get("epic", ""))
            if not epic:
                continue
            instrument_type = str(market.get("instrumentType", "")).upper()
            if instrument_type and "SHARE" not in instrument_type:
                continue
            epic_head = epic.split(".")[0].upper()
            if epic_head != upper.split(".")[0]:
                continue
            status = str(market.get("marketStatus", "UNKNOWN")).upper()
            # KALICI islem gorebilirlik: CLOSED bir enstrumani
            # diskalifiye ETMEZ (piyasa her aksam kapanir). Yalnizca
            # askiya alinmis/borsadan cikmis olanlar elenir.
            return InstrumentInfo(
                epic=epic,
                ticker=ticker,
                name=str(market.get("instrumentName", ticker)),
                margin_rate=float(market.get("marginFactor") or 0.20) / (
                    100.0 if str(market.get("marginFactorUnit", "")).upper() == "PERCENTAGE" else 1.0
                ),
                min_deal_size=float(market.get("minDealSize") or 1.0),
                deal_size_step=float(market.get("dealSizeStep") or 0.01),
                currency=str(market.get("currency") or "USD"),
                is_tradable=status not in PERMANENTLY_UNTRADEABLE,
                market_status=status,
            )
        return None

    # ------------------------------------------------------------------
    # Emirler
    # ------------------------------------------------------------------

    def update_stop(self, deal_id: str, stop_price: float) -> bool:
        """Acik pozisyonun stop seviyesini gunceller (PUT /positions/{id}).

        ATR takip stopu Capital.com tarafinda YOK; bu metod bizim
        hesapladigimiz yeni seviyeyi brokere yazar. Basarisizlik
        SESSIZ GECILMEZ: stop guncellenemezse pozisyon eski (daha
        uzak) stopla kalir ve risk hesabimiz gercegi yansitmaz.
        """
        resp = self._request(
            "PUT", f"/api/v1/positions/{deal_id}",
            json_body={"stopLevel": round(float(stop_price), 4)},
            limiter=self.limits.position,
        )
        if resp.status_code == 200:
            return True
        log.warning(
            "stop guncellenemedi (%s, %s): %s",
            deal_id, resp.status_code, resp.text[:120],
        )
        return False

    def place_order(self, request: OrderRequest) -> OrderResult:
        """Pozisyon ac. Bracket (stop + limit) ZORUNLU (Bolum 11.6)."""
        if not self.limits.demo_position_hourly.try_acquire():
            return OrderResult(
                request.deal_reference, OrderStatus.REJECTED,
                reject_reason="saatlik pozisyon POST limiti doldu",
            )

        body: dict = {
            "epic": request.epic,
            "direction": "BUY" if request.direction is Direction.LONG else "SELL",
            "size": request.size,
            "guaranteedStop": False,
            "stopLevel": request.stop_price,
            "profitLevel": request.take_profit,
        }
        if request.order_type in (OrderType.LIMIT, OrderType.MARKETABLE_LIMIT):
            body["level"] = request.limit_price

        # Oturum POST'tan ONCE kurulur: burada patlarsa emir kesin gonderilmemistir.
        try:
            self._ensure_session()
        except BrokerError as exc:
            raise OrderNotSent(str(exc)) from exc

        # Bu noktadan sonra herhangi bir istisna (Timeout/ConnectionError...) emrin
        # brokere ULASMIS olabilecegi anlamina gelir: sonuc BILINMIYOR (PENDING).
        try:
            resp = self._request(
                "POST", "/api/v1/positions", json_body=body, limiter=self.limits.position
            )
        except Exception as exc:  # noqa: BLE001
            log.error("POST /positions sonucu BILINMIYOR (%s): %s", request.deal_reference, exc)
            return OrderResult(
                request.deal_reference, OrderStatus.PENDING,
                reject_reason=f"sonuc bilinmiyor: {exc}",
            )
        if resp.status_code >= 500 or resp.status_code == 408:
            # Sunucu hatasi/zaman asimi: emir islenmis OLABILIR => sonuc bilinmiyor.
            # (429 = islenmedi, 4xx = reddedildi: asagida REJECTED kalir.)
            log.error("POST /positions HTTP %s: sonuc BILINMIYOR (%s)", resp.status_code, request.deal_reference)
            return OrderResult(
                request.deal_reference, OrderStatus.PENDING,
                reject_reason=f"sonuc bilinmiyor: HTTP {resp.status_code}: {resp.text[:200]}",
                raw={"status_code": resp.status_code},
            )
        if resp.status_code not in (200, 201):
            return OrderResult(
                request.deal_reference, OrderStatus.REJECTED,
                reject_reason=f"HTTP {resp.status_code}: {resp.text[:200]}",
                raw={"status_code": resp.status_code},
            )

        payload = resp.json() or {}
        broker_ref = payload.get("dealReference")
        try:
            confirm = self.confirm_deal(broker_ref) if broker_ref else {}
        except Exception as exc:  # noqa: BLE001 — emir gitti; onay alinamadi = PENDING
            log.error("onay alinamadi (%s): %s", broker_ref, exc)
            confirm = {}
        return self._result_from_confirmation(request, broker_ref, confirm)

    def confirm_deal(self, deal_reference: str) -> dict:
        """Emir sonucunu dogrular.

        Capital.com'da POST /positions yalnizca bir dealReference doner;
        emrin gercekten dolup dolmadigi ayri bir cagriyla ogrenilir.
        Bu adim atlanirsa sistem dolmamis emri dolmus sanar.
        """
        resp = self._request("GET", f"/api/v1/confirms/{deal_reference}")
        if resp.status_code != 200:
            return {}
        return resp.json() or {}

    def _result_from_confirmation(
        self, request: OrderRequest, broker_ref: str | None, confirm: dict
    ) -> OrderResult:
        status_text = str(confirm.get("dealStatus", "")).upper()
        size = float(confirm.get("size") or 0.0)
        level = confirm.get("level")

        if status_text in ("ACCEPTED", "OPENED"):
            status = OrderStatus.FILLED if size >= request.size * 0.999 else OrderStatus.PARTIALLY_FILLED
        elif status_text == "REJECTED":
            status = OrderStatus.REJECTED
        elif not confirm:
            status = OrderStatus.PENDING
        else:
            status = OrderStatus.PENDING

        return OrderResult(
            deal_reference=request.deal_reference,
            status=status,
            broker_deal_id=_position_deal_id(confirm) or broker_ref,
            filled_size=size,
            filled_price=float(level) if level is not None else None,
            reject_reason=confirm.get("reason") if status is OrderStatus.REJECTED else None,
            submitted_at=now_utc(),
            raw=confirm,
        )

    def close_position(self, broker_deal_id: str, size: float | None = None) -> OrderResult:
        body = {"size": size} if size is not None else None
        resp = self._request(
            "DELETE", f"/api/v1/positions/{broker_deal_id}",
            json_body=body, limiter=self.limits.position,
        )
        if resp.status_code not in (200, 201):
            return OrderResult(
                broker_deal_id, OrderStatus.REJECTED,
                reject_reason=f"kapatma basarisiz HTTP {resp.status_code}: {resp.text[:200]}",
            )
        payload = resp.json() or {}
        ref = payload.get("dealReference", broker_deal_id)
        confirm = self.confirm_deal(ref) if ref else {}
        # HTTP 200 yalniz istegin alindigini soyler; kapanmayi onay belirler.
        # Onay acikca REJECTED derse (orn. MARKET_CLOSED) pozisyon brokerda
        # hala acik: FILLED dersek ust katman hayalet kapanis kaydeder.
        if str(confirm.get("dealStatus", "")).upper() == "REJECTED":
            return OrderResult(
                deal_reference=ref,
                status=OrderStatus.REJECTED,
                broker_deal_id=broker_deal_id,
                reject_reason=f"kapatma reddedildi: {confirm.get('reason') or 'bilinmiyor'}",
                raw=confirm,
            )
        # Yalniz acik kabul (ACCEPTED/DELETED) FILLED'dir. Bos onay (alinamadi /
        # referans yok), dealStatus'suz ya da taninmayan yanit BILINMIYOR demektir:
        # PENDING doner, paper_engine pozisyonu get_positions ile dogrular.
        accepted = str(confirm.get("dealStatus", "")).upper() in ("ACCEPTED", "DELETED")
        return OrderResult(
            deal_reference=ref,
            status=OrderStatus.FILLED if accepted else OrderStatus.PENDING,
            broker_deal_id=broker_deal_id,
            filled_size=float(confirm.get("size") or size or 0.0),
            filled_price=float(confirm["level"]) if confirm.get("level") is not None else None,
            raw=confirm,
        )

    def get_closed_trade(self, broker_deal_id: str) -> ClosedTrade | None:
        """Kapanmis bir islemin GERCEKLESEN sonucu.

        NEDEN VAR: mutabakat, brokerda kapanmis ama yerelde acik
        gorunen bir pozisyonu bulunca islem defterine bir kayit yazmak
        zorunda. Cikis fiyatini TAHMIN etmek bu kaydi bozar.

        Olculdu (2026-09-11): DELL brokerda 508.55'ten kapandi, kotumser
        varsayim onu stop fiyatindan (437.59) yazdi — 3.1 kat hata.
        Asil tehlike de bu degildi: HEDEF dolan bir islem de stoptan
        yazilacakti, yani KAZANAN islem deftere KAYBEDEN olarak
        gececekti. Kalibrasyon ve `reflect` bu defteri okuyor.

        Capital.com `history/transactions` kaydinda `size` alani,
        adet DEGIL hesap para birimindeki GERCEKLESEN PnL'dir
        (`currency` alani onu soyler). Isim yaniltici oldugu icin
        burada acikca donusturulur.
        """
        try:
            resp = self._request("GET", "/api/v1/history/transactions")
        except Exception as exc:  # noqa: BLE001 — bilmemek uydurmaktan iyidir
            log.warning("islem gecmisi okunamadi: %s", exc)
            return None
        if resp.status_code != 200:
            return None

        for row in (resp.json() or {}).get("transactions", []) or []:
            if str(row.get("dealId", "")) != broker_deal_id:
                continue
            if str(row.get("transactionType", "")).upper() != "TRADE":
                continue
            try:
                pnl = float(row.get("size"))
            except (TypeError, ValueError):
                return None
            return ClosedTrade(
                broker_deal_id=broker_deal_id,
                pnl_account_ccy=pnl,
                currency=str(row.get("currency") or ""),
                closed_at=str(row.get("dateUtc") or row.get("date") or ""),
                note=str(row.get("note") or ""),
            )
        return None

    def get_positions(self) -> list[BrokerPosition]:
        resp = self._request("GET", "/api/v1/positions")
        if resp.status_code != 200:
            raise BrokerError(f"pozisyonlar alinamadi ({resp.status_code})")
        out: list[BrokerPosition] = []
        for item in (resp.json() or {}).get("positions", []) or []:
            pos = item.get("position", {})
            market = item.get("market", {})
            deal_id = str(pos.get("dealId") or "")
            if not deal_id:
                # Gercek ama YONETILEMEYEN maruziyet olabilir: sessiz gecilmez.
                log.error(
                    "deal id'siz pozisyon girisi atlandi (YONETILEMEYEN MARUZIYET olabilir): "
                    "epic=%s size=%s direction=%s",
                    market.get("epic"), pos.get("size"), pos.get("direction"),
                )
                continue
            out.append(
                BrokerPosition(
                    broker_deal_id=deal_id,
                    epic=str(market.get("epic", "")),
                    ticker=str(market.get("epic", "")).split(".")[0],
                    direction=Direction.LONG if str(pos.get("direction", "")).upper() == "BUY" else Direction.SHORT,
                    size=float(pos.get("size") or 0.0),
                    entry_price=float(pos.get("level") or 0.0),
                    stop_price=float(pos["stopLevel"]) if pos.get("stopLevel") is not None else None,
                    take_profit=float(pos["profitLevel"]) if pos.get("profitLevel") is not None else None,
                    current_price=float(market["bid"]) if market.get("bid") is not None else None,
                    unrealized_pnl=float(pos["upl"]) if pos.get("upl") is not None else None,
                )
            )
        return out

    def get_working_orders(self) -> list[BrokerOrder]:
        resp = self._request("GET", "/api/v1/workingorders")
        if resp.status_code != 200:
            raise BrokerError(f"acik emirler alinamadi ({resp.status_code})")
        out: list[BrokerOrder] = []
        for item in (resp.json() or {}).get("workingOrders", []) or []:
            order = item.get("workingOrderData", {})
            market = item.get("marketData", {})
            out.append(
                BrokerOrder(
                    broker_order_id=str(order.get("dealId", "")),
                    epic=str(market.get("epic", "")),
                    direction=Direction.LONG if str(order.get("direction", "")).upper() == "BUY" else Direction.SHORT,
                    size=float(order.get("orderSize") or 0.0),
                    order_type=OrderType.LIMIT,
                    limit_price=float(order["orderLevel"]) if order.get("orderLevel") is not None else None,
                )
            )
        return out

    def cancel_order(self, broker_order_id: str) -> bool:
        resp = self._request("DELETE", f"/api/v1/workingorders/{broker_order_id}")
        return resp.status_code in (200, 201)

    def get_account(self) -> AccountSnapshot:
        resp = self._request("GET", "/api/v1/accounts")
        if resp.status_code != 200:
            raise BrokerError(f"hesap alinamadi ({resp.status_code})")
        accounts = (resp.json() or {}).get("accounts", []) or []
        if not accounts:
            raise BrokerError("hesap listesi bos")
        target = next(
            (a for a in accounts if str(a.get("accountId")) == (self._session.account_id if self._session else None)),
            accounts[0],
        )
        balance = target.get("balance", {}) or {}
        return AccountSnapshot(
            equity=float(balance.get("balance") or 0.0) + float(balance.get("profitLoss") or 0.0),
            available_margin=float(balance.get("available") or 0.0),
            used_margin=float(balance.get("deposit") or 0.0),
            currency=str(target.get("currency") or "USD"),
            balance=float(balance.get("balance") or 0.0),
        )

    def stream_session(self) -> CapitalSession:
        """WS icin GECERLI oturum (CST + X-SECURITY-TOKEN).

        WS istemcisi her yeniden baglanmada bunu tazeden ister. Oturumu
        bir kez alip saklamak, uzun bir kopmadan sonra SURESI DOLMUS
        token'la baglanmaya calismak demekti: soket acilir, abonelik
        sessizce reddedilir ve akis "bagli" gorunurken hic veri gelmez.
        """
        return self._ensure_session()

    def set_leverage(self, leverages: dict[str, float]) -> bool:
        """Bolum 12.5: kaldirac `PUT /accounts/preferences` ile degistirilebilir."""
        resp = self._request(
            "PUT", "/api/v1/accounts/preferences",
            json_body={"leverages": leverages, "hedgingMode": False},
        )
        return resp.status_code == 200


class SubscriptionManager:
    """WebSocket abonelik yoneticisi — MAKS 40 ENSTRUMAN (Bolum 7.1).

    Bu sert limit "500 sembolu canli izle" planini dogrudan iptal eder.
    Cozum iki katmanli tarama: genis tarama ucretsiz veriyle 300-500
    sembolu tarar, en iyi 40'i buraya girer.

    KURAL: acik pozisyonu olan sembol listeden ASLA dusmez.
    """

    MAX_SUBSCRIPTIONS = 40

    def __init__(self, max_subscriptions: int = MAX_SUBSCRIPTIONS) -> None:
        if max_subscriptions > self.MAX_SUBSCRIPTIONS:
            raise ValueError(f"Capital.com sert limiti {self.MAX_SUBSCRIPTIONS} enstruman")
        self.max_subscriptions = max_subscriptions
        self._subscribed: set[str] = set()
        self._pinned: set[str] = set()

    @property
    def subscribed(self) -> set[str]:
        return set(self._subscribed)

    @property
    def capacity_left(self) -> int:
        return self.max_subscriptions - len(self._subscribed)

    def pin(self, epic: str) -> None:
        """Acik pozisyonu olan sembolu sabitler; asla dusurulmez."""
        self._pinned.add(epic)
        self._subscribed.add(epic)

    def unpin(self, epic: str) -> None:
        self._pinned.discard(epic)

    def reset_subscriptions(self) -> None:
        """Abone olunanlar bilgisini sifirlar; SABITLENENLER KALIR.

        WS oturumu koptugunda soket tarafi hicbir aboneligi hatirlamaz.
        Bu bilgi burada sifirlanmazsa `reconcile` "zaten aboneyim" deyip
        BOS bir ekleme listesi doner ve yeniden baglanan akis hicbir
        kotasyon almaz — baglanti saglikli gorunur, veri gelmez.

        Sabitlenenler (acik pozisyonlu semboller) korunur: onlarin
        listede kalmasi bir oturum ozelligi degil, risk kuralidir.
        """
        self._subscribed = set(self._pinned)

    def reconcile(self, desired: list[str]) -> tuple[list[str], list[str]]:
        """Istenen listeye gore abonelikleri gunceller.

        Args:
            desired: skor sirali aday listesi (en iyi once).

        Returns:
            (abone olunacaklar, abonelikten cikilacaklar)
        """
        keep = list(self._pinned)
        for epic in desired:
            if epic in self._pinned:
                continue
            if len(keep) >= self.max_subscriptions:
                break
            keep.append(epic)

        target = set(keep)
        to_add = sorted(target - self._subscribed)
        to_remove = sorted(self._subscribed - target)
        self._subscribed = target
        return to_add, to_remove


class WebSocketKeepAlive:
    """10 dakikalik WS oturum limitine karsi ping dongusu (Bolum 14.1).

    Ping araligi limitin yarisi (5 dk): tek bir kacan ping baglantiyi
    dusurmemeli.
    """

    def __init__(self, interval: timedelta = WS_PING_INTERVAL) -> None:
        self.interval = interval
        self.last_ping_at: datetime | None = None
        self.ping_count = 0

    def due(self, reference: datetime | None = None) -> bool:
        ref = reference or now_utc()
        if self.last_ping_at is None:
            return True
        return (ref - self.last_ping_at) >= self.interval

    def mark(self, reference: datetime | None = None) -> None:
        self.last_ping_at = reference or now_utc()
        self.ping_count += 1

    def seconds_until_due(self, reference: datetime | None = None) -> float:
        ref = reference or now_utc()
        if self.last_ping_at is None:
            return 0.0
        return max(0.0, (self.last_ping_at + self.interval - ref).total_seconds())


def _position_deal_id(confirm: dict) -> str | None:
    """Onay yanitindan POZISYONUN deal id'sini cikarir.

    IKI AYRI KIMLIK VAR ve karistirilmasi mutabakati bozar:

      confirm["dealId"]              -> EMRIN (islemin) kimligi
      confirm["affectedDeals"][i]    -> ETKILENEN POZISYONLARIN kimligi

    `GET /positions` ikincisini bildirir. Birincisini kaydedersek yerel
    kayit ile brokerin bildirdigi pozisyon ASLA eslesmez ve mutabakat
    her turda ayni pozisyonu hem "ghost" hem "missing" olarak raporlar.

    Canlida olculdu (2026-09-09 19:12):
        yerel  : 00000000-61b1-2160-0490-edf2000c819e   (emir dealId)
        broker : 00000000-61b1-2163-0490-edf2000c819e   (pozisyon dealId)
        -> [ghost_position] + [missing_position], her mutabakat turunda

    Bu, mutabakatin en kotu bozulma bicimidir: sistem bozuk degilken
    surekli kritik alarm uretir ve operator gercek uyusmazligi
    ayirt edemez hale gelir.

    OPENED olan etkilenen islem secilir; yoksa ilkine, o da yoksa
    emrin kendi kimligine dusulur.
    """
    affected = confirm.get("affectedDeals") or []
    if isinstance(affected, list) and affected:
        opened = [
            d for d in affected
            if isinstance(d, dict) and str(d.get("status", "")).upper() == "OPENED"
        ]
        chosen = opened[0] if opened else affected[0]
        if isinstance(chosen, dict) and chosen.get("dealId"):
            return str(chosen["dealId"])
    return confirm.get("dealId")


def _session_error(resp, base_url: str) -> str:  # noqa: ANN001
    """Oturum hatasini TANI EDILEBILIR bir mesaja cevirir.

    Ham hata kodu ("error.invalid.api.key") ne yapilacagini soylemez ve
    en sik iki sebep birbirine hic benzemez:

      invalid.api.key : anahtarin KENDISI bu sunucuda taninmiyor.
          Capital.com'da demo ve canli AYRI sunuculardir
          (demo-api-capital... / api-capital...). Canli hesap
          baglamindayken uretilen anahtar demo sunucusunda
          gecersizdir — anahtar demo'ya GECTIKTEN SONRA uretilmeli.

      invalid.details : anahtar tanindi ama kimlik/sifre yanlis.
          Neredeyse her zaman ayni sebep: CAPITAL_PASSWORD alanina
          hesap sifresi yazilmis. Oraya anahtari uretirken
          belirlenen CUSTOM PASSWORD gelir.

    Ikisini ayirmak, kullaniciyi yanlis yerde saatlerce aramaktan
    kurtarir.
    """
    body = resp.text[:200]
    environment = "DEMO" if "demo-" in base_url else "CANLI"
    lines = [
        f"Capital.com oturum acilamadi ({resp.status_code}): {body}",
        f"  Sunucu: {base_url}  ({environment})",
    ]

    if "invalid.api.key" in body:
        lines += [
            "",
            f"  Bu anahtar {environment} sunucusunda TANINMIYOR.",
            "",
            "  En olasi sebep: anahtar yanlis hesap baglaminda uretildi.",
            "  Capital.com'da demo ve canli ayri sistemlerdir; anahtari",
            "  DEMO hesabina gectikten SONRA uretmek gerekir:",
            "",
            "    1. Capital.com'da sag ustten hesap seciciyi acin",
            "    2. DEMO hesabini secin (canli degil)",
            "    3. Settings > API integrations > Generate API key",
            "    4. ./ruki setup_keys ile yeni anahtari girin",
            "",
            "  Diger olasiliklar: anahtar silinmis, suresi dolmus veya",
            "  duraklatilmis.",
        ]
    elif "invalid.details" in body:
        lines += [
            "",
            "  Anahtar TANINDI ama kimlik/sifre reddedildi.",
            "",
            "  Neredeyse her zaman ayni sebep: CAPITAL_PASSWORD alanina",
            "  hesap sifresi yazilmis. Oraya, anahtari uretirken",
            "  belirlediginiz CUSTOM PASSWORD gelir.",
            "",
            "    ./ruki setup_keys --only CAPITAL_PASSWORD",
        ]
    elif resp.status_code == 429:
        lines += ["", "  Hiz limiti. Oturum acma saniyede 1 istekle sinirli."]
    return "\n".join(lines)
