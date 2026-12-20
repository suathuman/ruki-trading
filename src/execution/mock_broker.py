"""Mock broker — anahtarsiz ucтan uca test icin.

Bu, "kendi paper motorumuzun" (Bolum 15.3) broker tarafidir. Amaci
Capital.com demo'nun YAPMADIGI seyi yapmak:

  "Capital.com demo hesabi gercegi gostermez. Demo tarafinda dolumlar
   fiilen istenen fiyatta deterministik gerceklesiyor; slipaj ve kismi
   dolumlar simule edilerek yok sayiliyor. Yani demo'da sistem harika
   gorunecek, canlida daha kotu calisacak."

Bu yuzden mock broker BILEREK zorludur: slipaj uygular, kismi dolum
uretir, bazen emir reddeder, bazen baglantiyi koparir. Sistem burada
calisiyorsa gercekte de calisma sansi vardir.
"""

from __future__ import annotations

import dataclasses

import random
from dataclasses import dataclass, field
from datetime import datetime

from src.core.types import Direction, Quote
from src.execution.broker_base import (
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
)
from src.utils.timeutils import now_utc


@dataclass
class MockMarket:
    """Simule edilen bir enstruman."""

    ticker: str
    price: float
    spread_pct: float = 0.001
    margin_rate: float = 0.20
    min_deal_size: float = 0.1
    deal_size_step: float = 0.01
    is_halted: bool = False
    atr: float = 2.0

    def quote(self, ts: datetime | None = None) -> Quote:
        half = self.price * self.spread_pct / 2
        return Quote(self.ticker, self.price - half, self.price + half, ts or now_utc())


@dataclass
class MockBrokerConfig:
    """Gercekciligi ayarlayan parametreler.

    Varsayilanlar KASITLI olarak kotumser: sistemin iyimser bir simulasyonda
    iyi gorunmesi hicbir sey ispatlamaz.
    """

    slippage_atr_fraction: float = 0.05     # dolum, ATR'nin %5'i kadar aleyhte
    partial_fill_probability: float = 0.10
    partial_fill_min_ratio: float = 0.5
    reject_probability: float = 0.02
    disconnect_probability: float = 0.0     # testlerde elle tetiklenir
    seed: int | None = 42


class MockBroker(Broker):
    """Deterministik (seed'li) ama gercekci broker simulasyonu."""

    name = "mock"

    def __init__(
        self,
        markets: dict[str, MockMarket] | None = None,
        equity: float = 2000.0,
        config: MockBrokerConfig | None = None,
        currency: str = "USD",
    ) -> None:
        self.cfg = config or MockBrokerConfig()
        self._rng = random.Random(self.cfg.seed)
        self.markets: dict[str, MockMarket] = markets or {}
        self._positions: dict[str, BrokerPosition] = {}
        self._orders: dict[str, BrokerOrder] = {}
        self._equity = equity
        self._realized_pnl = 0.0
        self._currency = currency
        self._connected = False
        self._deal_counter = 0
        self.is_disconnected = False
        self.order_log: list[tuple[OrderRequest, OrderResult]] = []
        self.stop_updates = 0

    # ---- baglanti ----

    def connect(self) -> None:
        self._connected = True
        self.is_disconnected = False

    def disconnect(self) -> None:
        self._connected = False

    def simulate_disconnect(self) -> None:
        """Test icin: broker baglantisi koptu."""
        self.is_disconnected = True

    def _guard(self) -> None:
        if self.is_disconnected:
            raise OrderNotSent("broker baglantisi kopuk (simule edildi)")

    # ---- piyasa ----

    def set_market(self, market: MockMarket) -> None:
        self.markets[market.ticker] = market

    def set_price(self, ticker: str, price: float) -> None:
        if ticker in self.markets:
            self.markets[ticker].price = price

    def get_quote(self, epic: str) -> Quote:
        self._guard()
        market = self.markets.get(epic)
        if market is None:
            raise BrokerError(f"bilinmeyen enstruman: {epic}")
        return market.quote()

    def find_instrument(self, ticker: str) -> InstrumentInfo | None:
        market = self.markets.get(ticker)
        if market is None:
            return None
        return InstrumentInfo(
            epic=ticker, ticker=ticker, name=f"{ticker} (mock)",
            margin_rate=market.margin_rate, min_deal_size=market.min_deal_size,
            deal_size_step=market.deal_size_step, currency=self._currency,
            is_tradable=not market.is_halted,
        )

    # ---- emirler ----

    def place_order(self, request: OrderRequest) -> OrderResult:
        self._guard()
        market = self.markets.get(request.epic)
        if market is None:
            result = OrderResult(request.deal_reference, OrderStatus.REJECTED, reject_reason="bilinmeyen enstruman")
            self.order_log.append((request, result))
            return result
        if market.is_halted:
            result = OrderResult(request.deal_reference, OrderStatus.REJECTED, reject_reason="enstruman halted")
            self.order_log.append((request, result))
            return result

        # Broker bazen reddeder — gercek hayatta olur ve kod bunu kaldirmali.
        if self._rng.random() < self.cfg.reject_probability:
            result = OrderResult(
                request.deal_reference, OrderStatus.REJECTED,
                reject_reason="broker reddi (simule): gecici likidite yok",
            )
            self.order_log.append((request, result))
            return result

        quote = market.quote()
        base = quote.ask if request.direction is Direction.LONG else quote.bid
        # Slipaj HER ZAMAN aleyhte: iyimser slipaj varsaymak, backtest'in
        # yalan soylemesinin en yaygin sebebi.
        slip = market.atr * self.cfg.slippage_atr_fraction
        fill_price = base + request.direction.sign * slip

        size = request.size
        status = OrderStatus.FILLED
        if self._rng.random() < self.cfg.partial_fill_probability:
            ratio = self._rng.uniform(self.cfg.partial_fill_min_ratio, 0.99)
            size = round(request.size * ratio, 6)
            status = OrderStatus.PARTIALLY_FILLED

        self._deal_counter += 1
        deal_id = f"MOCK-{self._deal_counter:06d}"
        self._positions[deal_id] = BrokerPosition(
            broker_deal_id=deal_id,
            epic=request.epic,
            ticker=request.ticker,
            direction=request.direction,
            size=size,
            entry_price=fill_price,
            stop_price=request.stop_price,
            take_profit=request.take_profit,
            current_price=quote.mid,
        )
        result = OrderResult(
            deal_reference=request.deal_reference,
            status=status,
            broker_deal_id=deal_id,
            filled_size=size,
            filled_price=fill_price,
            submitted_at=now_utc(),
        )
        self.order_log.append((request, result))
        return result

    def close_position(self, broker_deal_id: str, size: float | None = None) -> OrderResult:
        self._guard()
        pos = self._positions.get(broker_deal_id)
        if pos is None:
            return OrderResult(broker_deal_id, OrderStatus.REJECTED, reject_reason="pozisyon yok")

        market = self.markets.get(pos.epic)
        quote = market.quote() if market else None
        exit_price = (quote.bid if pos.direction is Direction.LONG else quote.ask) if quote else pos.entry_price
        if market:
            exit_price -= pos.direction.sign * market.atr * self.cfg.slippage_atr_fraction

        close_size = size if size is not None else pos.size
        pnl = (exit_price - pos.entry_price) * pos.direction.sign * close_size
        self._realized_pnl += pnl
        self._equity += pnl

        if close_size >= pos.size - 1e-9:
            del self._positions[broker_deal_id]
        else:
            self._positions[broker_deal_id] = BrokerPosition(
                **{**pos.__dict__, "size": pos.size - close_size}
            )

        return OrderResult(
            deal_reference=f"close-{broker_deal_id}",
            status=OrderStatus.FILLED,
            broker_deal_id=broker_deal_id,
            filled_size=close_size,
            filled_price=exit_price,
            submitted_at=now_utc(),
            raw={"realized_pnl": pnl},
        )

    def get_positions(self) -> list[BrokerPosition]:
        self._guard()
        out = []
        for pos in self._positions.values():
            market = self.markets.get(pos.epic)
            price = market.price if market else pos.entry_price
            upl = (price - pos.entry_price) * pos.direction.sign * pos.size
            out.append(BrokerPosition(**{**pos.__dict__, "current_price": price, "unrealized_pnl": upl}))
        return out

    def get_working_orders(self) -> list[BrokerOrder]:
        self._guard()
        return list(self._orders.values())

    def update_stop(self, deal_id: str, stop_price: float) -> bool:
        """Takip stopu guncellemesi — mock tarafinda gercek etki.

        Test edilen sey stopun GERCEKTEN degismesi; sadece True
        dondurmek, takip mantigindaki bir hatayi gizlerdi.
        """
        # BrokerPosition frozen; yerine yenisi yazilir. Frozen olmasi
        # kasitli — broker durumu yerel olarak "duzeltilebilir" olsaydi
        # mutabakat anlamsizlasirdi.
        for key, position in self._positions.items():
            if position.broker_deal_id == deal_id:
                self._positions[key] = dataclasses.replace(
                    position, stop_price=float(stop_price)
                )
                self.stop_updates += 1
                return True
        return False

    def cancel_order(self, broker_order_id: str) -> bool:
        return self._orders.pop(broker_order_id, None) is not None

    def get_account(self) -> AccountSnapshot:
        self._guard()
        used = sum(
            p.size * p.entry_price * (self.markets[p.epic].margin_rate if p.epic in self.markets else 0.20)
            for p in self._positions.values()
        )
        unrealized = sum(
            (self.markets[p.epic].price - p.entry_price) * p.direction.sign * p.size
            for p in self._positions.values()
            if p.epic in self.markets
        )
        return AccountSnapshot(
            equity=self._equity + unrealized,
            available_margin=self._equity + unrealized - used,
            used_margin=used,
            currency=self._currency,
            balance=self._equity,
        )

    # ---- test yardimcilari ----

    def trigger_stops(self) -> list[OrderResult]:
        """Fiyat stop seviyesini gectiyse pozisyonlari kapatir.

        Gercek brokerda bunu broker yapar (bracket order); mock'ta biz
        cagiriyoruz. Backtest motoru mum ici stop tetiklemesini kendisi
        yonetir.
        """
        results = []
        for deal_id, pos in list(self._positions.items()):
            market = self.markets.get(pos.epic)
            if market is None or pos.stop_price is None:
                continue
            hit = (
                market.price <= pos.stop_price
                if pos.direction is Direction.LONG
                else market.price >= pos.stop_price
            )
            if hit:
                results.append(self.close_position(deal_id))
        return results

    def inject_ghost_position(self, position: BrokerPosition) -> None:
        """Mutabakat testi icin: brokerda olup yerelde olmayan pozisyon."""
        self._positions[position.broker_deal_id] = position

    @property
    def realized_pnl(self) -> float:
        return self._realized_pnl
