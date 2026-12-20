"""Alpaca broker — GERCEK HISSE, komisyonsuz (Bolum 5, 6).

NEDEN GEREKLI (olculdu):
  `earnings_drift` maliyet kapisini Capital.com CFD'sinde GECEMIYOR
  (1.75x) ama gercek hissede GECIYOR (3.66x). Fark yapisal:

      Capital.com CFD    spread %0.200 + slipaj %0.200 + finansman %0.100
      Alpaca hisse       spread %0.040 + slipaj %0.200 + finansman %0.000

  Gecelik finansman gercek hissede (nakit hesap) YOKTUR ve spread borsa
  spread'idir, broker marji degildir.

BOLUM 11.6 KISITI:
  Spesifikasyon `cfd_only: true` diyor; gerekcesi acik: "Capital.com'da
  gercek hisse islemlerinde stop loss ve take profit ayarlanamiyor."

  Bu bir CAPITAL.COM kisitidir, gercek hisse kisiti degil. Alpaca
  bracket emri (OTO) destekler: giris + stop loss + take profit tek
  emirde gonderilir. Yani stopsuz pozisyon yasagi (Bolum 2.3) burada da
  korunur — hatta broker tarafinda.

ORTAM KAPISI (Bolum 20.2):
  Capital.com'daki ile ayni disiplin: host `Environment`ten TURETILIR,
  serbest URL kabul edilmez. Alpaca'da paper ve canli AYRI anahtar
  kullanir ama yine de yanlis host'a canli anahtarla baglanmak
  mumkundur — bu yuzden ayni koruma.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime

from src.config.schema import Environment
from src.core.types import Direction, Quote
from src.execution.broker_base import (
    AccountSnapshot,
    Broker,
    BrokerError,
    BrokerOrder,
    BrokerPosition,
    InstrumentInfo,
    OrderRequest,
    OrderResult,
    OrderStatus,
    OrderType,
)
from src.execution.rate_limit import TokenBucket
from src.utils.timeutils import UTC, now_utc

log = logging.getLogger(__name__)

# Host'lar ortamdan TURETILIR (Bolum 20.2). Yanlis host = gercek parayla test.
ALPACA_HOSTS: dict[Environment, str] = {
    Environment.DEMO: "https://paper-api.alpaca.markets",
    Environment.LIVE: "https://api.alpaca.markets",
}
DATA_HOST = "https://data.alpaca.markets"

# Alpaca ucretsiz katman: 200 istek/dakika. Guvenli pay birakiliyor.
ALPACA_RATE_PER_SECOND = 3.0


@dataclass(frozen=True)
class AlpacaCredentials:
    key: str
    secret: str

    @classmethod
    def from_env(cls, env: dict | None = None) -> AlpacaCredentials | None:
        e = os.environ if env is None else env
        key, secret = e.get("ALPACA_API_KEY"), e.get("ALPACA_API_SECRET")
        return cls(key, secret) if key and secret else None


class AlpacaBroker(Broker):
    """Alpaca gercek hisse brokeri (komisyonsuz)."""

    name = "alpaca"

    def __init__(
        self,
        environment: Environment,
        credentials: AlpacaCredentials | None = None,
        session=None,  # noqa: ANN001
        env: dict | None = None,
    ) -> None:
        # --- HOST TURETME: serbest URL KABUL EDILMEZ ---
        if environment not in ALPACA_HOSTS:
            raise ValueError(
                f"{environment.value} ortami Alpaca ile kullanilamaz "
                "(paper ortami brokera baglanmaz)"
            )
        self.environment = environment
        self.base_url = ALPACA_HOSTS[environment]

        creds = credentials or AlpacaCredentials.from_env(env)
        if creds is None:
            raise BrokerError(
                "ALPACA_API_KEY / ALPACA_API_SECRET tanimli degil. "
                "Paper ve canli AYRI anahtar kullanir; canli anahtari paper "
                "host'una vermek hesabi karistirir."
            )
        self._creds = creds
        self._http = session
        self._limiter = TokenBucket(ALPACA_RATE_PER_SECOND, "alpaca")
        self._connected = False
        self._instrument_cache: dict[str, InstrumentInfo] = {}

    # ------------------------------------------------------------------

    def _client(self):  # noqa: ANN202
        if self._http is None:
            import requests

            self._http = requests.Session()
        return self._http

    def _headers(self) -> dict[str, str]:
        return {
            "APCA-API-KEY-ID": self._creds.key,
            "APCA-API-SECRET-KEY": self._creds.secret,
            "Content-Type": "application/json",
        }

    def _request(self, method: str, path: str, *, host: str | None = None, **kwargs):  # noqa: ANN202
        self._limiter.acquire()
        return self._client().request(
            method, f"{host or self.base_url}{path}",
            headers=self._headers(), timeout=20, **kwargs,
        )

    # ------------------------------------------------------------------
    # Baglanti
    # ------------------------------------------------------------------

    def connect(self) -> None:
        """Hesabi dogrular. Idempotent."""
        resp = self._request("GET", "/v2/account")
        if resp.status_code != 200:
            raise BrokerError(f"Alpaca hesabi dogrulanamadi ({resp.status_code}): {resp.text[:200]}")

        payload = resp.json()
        status = payload.get("status")
        if status != "ACTIVE":
            raise BrokerError(f"Alpaca hesabi aktif degil: {status}")

        # Kisitli bir hesapta emir gondermek sessizce basarisiz olur.
        if payload.get("trading_blocked") or payload.get("account_blocked"):
            raise BrokerError("Alpaca hesabi islem yapmaya kapali (trading_blocked)")

        self._connected = True
        log.info(
            "Alpaca baglandi (%s, hesap %s, ozkaynak %s %s)",
            self.environment.value, payload.get("account_number"),
            payload.get("equity"), payload.get("currency"),
        )

    def disconnect(self) -> None:
        self._connected = False

    # ------------------------------------------------------------------
    # Piyasa verisi
    # ------------------------------------------------------------------

    def get_quote(self, epic: str) -> Quote:
        """Anlik kotasyon (Bolum 7.3 kural 3: emir aninda fiyat BROKERDAN).

        Ucretsiz katmanda IEX beslemesi kullanilir; Bolum 7.3 bunun bir
        ORNEKLEM oldugunu ve sapmanin olculmesi gerektigini soyluyor.
        """
        resp = self._request(
            "GET", f"/v2/stocks/{epic}/quotes/latest",
            host=DATA_HOST, params={"feed": "iex"},
        )
        if resp.status_code != 200:
            raise BrokerError(f"kotasyon alinamadi {epic} ({resp.status_code})")

        quote = (resp.json() or {}).get("quote", {})
        bid, ask = quote.get("bp"), quote.get("ap")
        if not bid or not ask:
            raise BrokerError(f"{epic} icin bid/ask yok — islem yapilmaz")

        stamp = quote.get("t")
        ts = now_utc()
        if stamp:
            try:
                ts = datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(UTC)
            except ValueError:
                pass
        return Quote(ticker=epic, bid=float(bid), ask=float(ask), ts=ts)

    def find_instrument(self, ticker: str) -> InstrumentInfo | None:
        """Alpaca'da ticker = sembol; yine de ISLEM GORULEBILIRLIK dogrulanir.

        Capital.com'un aksine epic cevrimi gerekmez, ama sembolun
        `tradable` ve `shortable` durumu emir gondermeden ONCE bilinmeli.
        """
        cached = self._instrument_cache.get(ticker)
        if cached is not None:
            return cached

        resp = self._request("GET", f"/v2/assets/{ticker}")
        if resp.status_code != 200:
            log.info("%s Alpaca'da bulunamadi (%s)", ticker, resp.status_code)
            return None

        asset = resp.json() or {}
        if not asset.get("tradable"):
            log.info("%s Alpaca'da islem gormuyor", ticker)
            return None

        info = InstrumentInfo(
            epic=asset.get("symbol", ticker),
            ticker=ticker,
            name=asset.get("name", ticker),
            # Nakit hesapta gercek hisse: marj orani %100 (kaldirac yok).
            # Marjin hesabinda Reg-T %50'dir; muhafazakar olan secilir.
            margin_rate=1.0,
            min_deal_size=0.0,
            # Alpaca kesirli hisse destekler — 2.000 $ hesapta bu ONEMLI:
            # lot yuvarlamasi yuzunden islem kacirmayiz (bkz. sizing.py).
            deal_size_step=0.001 if asset.get("fractionable") else 1.0,
            currency="USD",
            is_tradable=True,
        )
        self._instrument_cache[ticker] = info
        return info

    # ------------------------------------------------------------------
    # Emirler
    # ------------------------------------------------------------------

    def update_stop(self, deal_id: str, stop_price: float) -> bool:
        """Bracket emrinin stop bacagini gunceller (PATCH /orders/{id}).

        Alpaca'da stop, bracket emrinin bir BACAGIDIR; pozisyonun
        alani degil. Bu yuzden guncellenen sey emirdir.
        """
        resp = self._request(
            "PATCH", f"/v2/orders/{deal_id}",
            json_body={"stop_price": str(round(float(stop_price), 2))},
        )
        if resp.status_code in (200, 204):
            return True
        log.warning(
            "Alpaca stop guncellenemedi (%s, %s): %s",
            deal_id, resp.status_code, resp.text[:120],
        )
        return False

    def place_order(self, request: OrderRequest) -> OrderResult:
        """Bracket emri gonderir: giris + stop loss + take profit.

        Bolum 11.6'nin stopsuz-pozisyon yasagi burada BROKER TARAFINDA
        saglanir: `order_class=bracket` ile stop ve hedef ayni emirde
        gider; giris dolarsa korumalar otomatik devreye girer.
        """
        body: dict = {
            "symbol": request.epic,
            "qty": str(request.size),
            "side": "buy" if request.direction is Direction.LONG else "sell",
            "time_in_force": "day",
            "client_order_id": request.deal_reference,  # idempotency (Bolum 14.2)
            "order_class": "bracket",
            "stop_loss": {"stop_price": str(round(request.stop_price, 2))},
            "take_profit": {"limit_price": str(round(request.take_profit, 2))},
        }
        if request.order_type is OrderType.MARKET:
            body["type"] = "market"
        else:
            body["type"] = "limit"
            body["limit_price"] = str(round(request.limit_price or request.stop_price, 2))

        resp = self._request("POST", "/v2/orders", json=body)

        # 422: bracket kurallari ihlal edilmis (or. stop yanlis tarafta).
        # Bolum 11.6: bracket reddedilirse POZISYON ACILMAZ.
        if resp.status_code == 422:
            return OrderResult(
                request.deal_reference, OrderStatus.REJECTED,
                reject_reason=f"bracket reddedildi: {resp.text[:200]}",
            )
        if resp.status_code not in (200, 201):
            return OrderResult(
                request.deal_reference, OrderStatus.REJECTED,
                reject_reason=f"HTTP {resp.status_code}: {resp.text[:200]}",
                raw={"status_code": resp.status_code},
            )

        payload = resp.json() or {}
        return self._result_from_order(request.deal_reference, payload)

    def _result_from_order(self, deal_reference: str, payload: dict) -> OrderResult:
        status_text = str(payload.get("status", "")).lower()
        filled_qty = float(payload.get("filled_qty") or 0.0)
        requested = float(payload.get("qty") or 0.0)
        avg_price = payload.get("filled_avg_price")

        if status_text in ("filled",):
            status = OrderStatus.FILLED
        elif status_text in ("partially_filled",):
            status = OrderStatus.PARTIALLY_FILLED
        elif status_text in ("rejected", "canceled", "expired"):
            status = OrderStatus.REJECTED
        else:
            # accepted / new / pending_new — henuz dolmadi
            status = OrderStatus.PENDING

        # Kismi dolum, `filled_qty < qty` ile de anlasilir; Alpaca durumu
        # gec guncelleyebilir.
        if status is OrderStatus.PENDING and 0 < filled_qty < requested:
            status = OrderStatus.PARTIALLY_FILLED

        return OrderResult(
            deal_reference=deal_reference,
            status=status,
            broker_deal_id=payload.get("id"),
            filled_size=filled_qty,
            filled_price=float(avg_price) if avg_price else None,
            reject_reason=payload.get("reason") if status is OrderStatus.REJECTED else None,
            submitted_at=now_utc(),
            raw=payload,
        )

    def close_position(self, broker_deal_id: str, size: float | None = None) -> OrderResult:
        """Pozisyonu kapatir.

        Alpaca pozisyonlari SEMBOL bazlidir (deal id degil). `broker_deal_id`
        burada sembol olarak kullanilir — mock ve Capital.com ile ayni
        arayuz korunur.
        """
        params = {"qty": str(size)} if size is not None else {"percentage": "100"}
        resp = self._request("DELETE", f"/v2/positions/{broker_deal_id}", params=params)
        if resp.status_code not in (200, 207):
            return OrderResult(
                broker_deal_id, OrderStatus.REJECTED,
                reject_reason=f"kapatma basarisiz HTTP {resp.status_code}: {resp.text[:200]}",
            )
        payload = resp.json() or {}
        return self._result_from_order(f"close-{broker_deal_id}", payload)

    def get_positions(self) -> list[BrokerPosition]:
        resp = self._request("GET", "/v2/positions")
        if resp.status_code != 200:
            raise BrokerError(f"pozisyonlar alinamadi ({resp.status_code})")

        # Acik bracket emirlerinden stop/hedef seviyelerini topla:
        # Bolum 24 "her pozisyonun broker tarafinda stop'u var" denetimi
        # bu bilgiye dayanir.
        protection = self._protection_levels()

        out: list[BrokerPosition] = []
        for item in resp.json() or []:
            symbol = item.get("symbol", "")
            qty = float(item.get("qty") or 0.0)
            stop, target = protection.get(symbol, (None, None))
            out.append(
                BrokerPosition(
                    broker_deal_id=symbol,  # Alpaca'da pozisyon kimligi semboldur
                    epic=symbol,
                    ticker=symbol,
                    direction=Direction.LONG if qty >= 0 else Direction.SHORT,
                    size=abs(qty),
                    entry_price=float(item.get("avg_entry_price") or 0.0),
                    stop_price=stop,
                    take_profit=target,
                    current_price=float(item["current_price"]) if item.get("current_price") else None,
                    unrealized_pnl=float(item["unrealized_pl"]) if item.get("unrealized_pl") else None,
                )
            )
        return out

    def _protection_levels(self) -> dict[str, tuple[float | None, float | None]]:
        """Acik emirlerden sembol basina (stop, hedef) seviyeleri."""
        try:
            resp = self._request("GET", "/v2/orders", params={"status": "open", "limit": 500})
            if resp.status_code != 200:
                return {}
        except Exception:  # noqa: BLE001
            return {}

        levels: dict[str, list[float | None]] = {}
        for order in resp.json() or []:
            symbol = order.get("symbol")
            if not symbol:
                continue
            slot = levels.setdefault(symbol, [None, None])
            order_type = str(order.get("type", ""))
            if "stop" in order_type and order.get("stop_price"):
                slot[0] = float(order["stop_price"])
            elif order_type == "limit" and order.get("limit_price"):
                slot[1] = float(order["limit_price"])
        return {k: (v[0], v[1]) for k, v in levels.items()}

    def get_working_orders(self) -> list[BrokerOrder]:
        resp = self._request("GET", "/v2/orders", params={"status": "open", "limit": 500})
        if resp.status_code != 200:
            raise BrokerError(f"acik emirler alinamadi ({resp.status_code})")

        out: list[BrokerOrder] = []
        for order in resp.json() or []:
            limit_price = order.get("limit_price")
            out.append(
                BrokerOrder(
                    broker_order_id=str(order.get("id", "")),
                    epic=str(order.get("symbol", "")),
                    direction=Direction.LONG if order.get("side") == "buy" else Direction.SHORT,
                    size=float(order.get("qty") or 0.0),
                    order_type=OrderType.LIMIT if limit_price else OrderType.MARKET,
                    limit_price=float(limit_price) if limit_price else None,
                )
            )
        return out

    def cancel_order(self, broker_order_id: str) -> bool:
        resp = self._request("DELETE", f"/v2/orders/{broker_order_id}")
        return resp.status_code in (200, 204)

    def get_account(self) -> AccountSnapshot:
        resp = self._request("GET", "/v2/account")
        if resp.status_code != 200:
            raise BrokerError(f"hesap alinamadi ({resp.status_code})")

        payload = resp.json() or {}
        equity = float(payload.get("equity") or 0.0)
        return AccountSnapshot(
            equity=equity,
            available_margin=float(payload.get("buying_power") or 0.0),
            used_margin=max(0.0, equity - float(payload.get("cash") or 0.0)),
            currency=str(payload.get("currency") or "USD"),
            balance=float(payload.get("cash") or 0.0),
        )

    def is_market_open(self) -> bool:
        """Borsa acik mi — brokerin kendi takvimi.

        `pandas_market_calendars` yerel bir hesaptir; brokerin kendi
        cevabi yarim gunler ve beklenmedik kapanislarda dogrudur.
        """
        resp = self._request("GET", "/v2/clock")
        if resp.status_code != 200:
            return False
        return bool((resp.json() or {}).get("is_open"))
