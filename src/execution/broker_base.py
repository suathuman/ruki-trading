"""Broker soyut arayuzu (Bolum 6, 14).

Tum broker implementasyonlari (Capital.com, Alpaca, mock) bu arayuzu
uygular. Emir yoneticisi ve mutabakat SADECE bu arayuzu gorur; boylece
"paper motorunda calisti ama canlida farkli davrandi" sinifi hatalar
tip duzeyinde daralir.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

from src.core.types import Direction, Quote


class OrderType(str, Enum):
    MARKET = "market"
    LIMIT = "limit"
    MARKETABLE_LIMIT = "marketable_limit"


class OrderStatus(str, Enum):
    PENDING = "pending"
    FILLED = "filled"
    PARTIALLY_FILLED = "partially_filled"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class OrderRequest:
    """Brokera gonderilecek emir.

    `deal_reference` idempotency anahtaridir (Bolum 14.2): ag hatasi
    sonrasi cift emir felakettir, bu yuzden her emir benzersiz ve
    tekrarlanabilir bir referans tasir.

    `stop_price` ve `take_profit` ZORUNLU alanlardir (Bolum 11.6):
    bracket reddedilirse pozisyon acilmaz, lokal stop kullanilmaz.
    """

    deal_reference: str
    epic: str
    ticker: str
    direction: Direction
    size: float
    order_type: OrderType
    stop_price: float
    take_profit: float
    limit_price: float | None = None
    metadata: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.size <= 0:
            raise ValueError("emir boyutu pozitif olmali")
        if self.stop_price <= 0 or self.take_profit <= 0:
            raise ValueError(
                "stop ve take profit zorunlu (Bolum 11.6: stopsuz pozisyon yasak)"
            )
        if self.order_type in (OrderType.LIMIT, OrderType.MARKETABLE_LIMIT) and self.limit_price is None:
            raise ValueError(f"{self.order_type.value} emri limit fiyati gerektirir")


@dataclass(frozen=True)
class ClosedTrade:
    """Brokerin bildirdigi GERCEKLESEN islem sonucu.

    PnL HESAP para birimindedir (`currency`), enstruman biriminde
    degil. Ikisini karistirmak kur farki kadar sessiz hata uretir.
    """

    broker_deal_id: str
    pnl_account_ccy: float
    currency: str = ""
    closed_at: str = ""
    note: str = ""


@dataclass(frozen=True)
class OrderResult:
    deal_reference: str
    status: OrderStatus
    broker_deal_id: str | None = None
    filled_size: float = 0.0
    filled_price: float | None = None
    reject_reason: str | None = None
    submitted_at: datetime | None = None
    raw: dict = field(default_factory=dict)

    @property
    def is_filled(self) -> bool:
        return self.status is OrderStatus.FILLED

    @property
    def is_partial(self) -> bool:
        return self.status is OrderStatus.PARTIALLY_FILLED

    @property
    def has_position(self) -> bool:
        return self.filled_size > 0


@dataclass(frozen=True)
class BrokerPosition:
    """Brokerin bildirdigi pozisyon. Mutabakatta DOGRU kabul edilen taraf."""

    broker_deal_id: str
    epic: str
    ticker: str
    direction: Direction
    size: float
    entry_price: float
    stop_price: float | None
    take_profit: float | None
    current_price: float | None = None
    unrealized_pnl: float | None = None

    @property
    def has_stop(self) -> bool:
        """Bolum 24 kabul kriteri: her pozisyonun broker tarafinda stop'u var."""
        return self.stop_price is not None and self.stop_price > 0


@dataclass(frozen=True)
class BrokerOrder:
    broker_order_id: str
    epic: str
    direction: Direction
    size: float
    order_type: OrderType
    limit_price: float | None
    created_at: datetime | None = None


@dataclass(frozen=True)
class AccountSnapshot:
    equity: float
    available_margin: float
    used_margin: float
    currency: str
    balance: float | None = None


@dataclass(frozen=True)
class InstrumentInfo:
    """Enstruman meta verisi — epic eslemesi icin.

    ESLEME ile ISLEM GOREBILIRLIK AYRIDIR:
      `epic` cozumlemesi bir HARITA islemidir ve piyasanin o anda acik
      olup olmamasiyla ilgisi yoktur. `is_tradable` ise ANLIK durumdur.

      Ikisini birlestirmek gercek bir hataya yol acti: sistem hafta
      sonu hicbir sembolu cozemiyordu, cunku hepsinin marketStatus
      degeri CLOSED'di. Yani tum hazirlik islerinin (evren kurma,
      epic haritasi cikarma) yalnizca seans saatlerinde yapilabilmesi
      gerekiyordu — oysa bu isler tam olarak seans disinda yapilir.
    """

    epic: str
    ticker: str
    name: str
    margin_rate: float
    min_deal_size: float
    deal_size_step: float
    currency: str
    is_tradable: bool
    """Bu enstruman GENEL OLARAK islem gorebilir mi?

    KALICI bir ozelliktir: enstrumanin CFD'si var mi, askiya alinmis
    mi, borsadan cikmis mi. Piyasanin o anda kapali olmasi bu degeri
    ETKILEMEZ.

    Ayrim kritik cunku bu deger ONBELLEKLENIR. Anlik durumu buraya
    koymak sessiz bir kilitlenme uretirdi: hafta sonu kurulan bir
    harita tum sembolleri "islem goremez" olarak kaydeder, pazartesi
    onbellekten okunur ve sistem hicbir emir veremez. Kimse de
    "neden islem yok" sorusunun cevabini burada aramaz.

    Anlik durum icin `is_open_now` kullanilir.
    """

    market_status: str = "UNKNOWN"
    """Brokerin bildirdigi ham durum: TRADEABLE, CLOSED, SUSPENDED..."""

    max_deal_size: float = 0.0
    """0 = bilinmiyor. Ust sinir asilirsa emir reddedilir."""

    broker_trailing_stop: bool = False
    """Broker TARAFINDA takip stopu destekliyor mu?

    Capital.com hisse CFD'lerinde `trailingStopsPreference` degeri
    NOT_AVAILABLE geliyor. Bolum 9.2 ATR takip stopu sart kosuyor;
    broker desteklemiyorsa bu MANTIK BIZDE calismak zorunda ve
    stop seviyesi her barda guncellenmelidir.

    Bu bayragi yok saymak sessiz bir hata uretirdi: takip stopu
    kurulmus SANILIR, aslinda sabit stopla islem yapilir ve fat tail
    kesilir (olculdu: PF 0.48 -> 0.23).
    """

    opening_hours: object | None = None
    """Mekanin bildirdigi islem saatleri (VenueHours) — borsa
    takviminden AYRIDIR.

    Borsa takvimi ABD seansini bilir (13:30-20:00 UTC); emri
    gonderdigimiz yer ise CFD saglayicisidir ve saatleri farklidir.
    Olculdu: Capital.com AAPL CFD'si PAZARTESI 21:00'a kadar kapali,
    yani ABD seansinin tamami mekan disinda. O saatlerde gonderilen
    her emir reddedilir.
    """

    details_loaded: bool = False
    """Marj/lot degerleri GERCEK mi yoksa varsayilan mi?

    Arama uc noktasi marginFactor ve minDealSize DONDURMUYOR; yalnizca
    /markets/{epic} detayinda varlar. Bunu fark etmeden varsayilan
    kullanmak, pozisyon boyutunu 10 kat yanlis hesaplatiyordu
    (varsayilan minDealSize 1.0, gercegi 0.1).
    """

    @property
    def is_mapped(self) -> bool:
        """Epic cozumlendi mi? Islem gorebilirlikten BAGIMSIZDIR."""
        return bool(self.epic)

    @property
    def is_open_now(self) -> bool:
        """Piyasa SU AN acik mi — anlik, onbelleklenmemeli."""
        return self.market_status in ("TRADEABLE", "EDITS_ONLY")


class BrokerError(RuntimeError):
    pass


class OrderNotSent(BrokerError):
    """Hata, emir isteginin brokere GONDERILMESINDEN ONCE olustu (orn. oturum acilamadi).

    Yalnizca bu hata icin emri koşulsuz yeniden denemek guvenlidir. Diger her
    BrokerError'da emrin brokere ulasmis olma ihtimali vardir.
    """


class TrailingStopUnsupported(BrokerError):
    """Broker takip stopunu KENDISI yonetemiyor.

    Bu bir hata degil bir OLGUdur ve sessizce gecilmemelidir: takip
    mantigi bizde calismak zorundadir ve stop her barda guncellenmelidir.
    """


class Broker(ABC):
    """Tum brokerlar bu arayuzu uygular."""

    name: str

    @abstractmethod
    def update_stop(self, deal_id: str, stop_price: float) -> bool:
        """Acik bir pozisyonun stop seviyesini gunceller.

        NEDEN ARAYUZUN PARCASI:
          Bolum 9.2 ATR TAKIP stopu sart kosuyor ve olculen edge ona
          bagli (sabit hedefe cevrildiginde PF 0.48 -> 0.23 dustu).
          Capital.com hisse CFD'lerinde broker tarafli takip stopu
          YOK (`trailingStopsPreference: NOT_AVAILABLE`), yani takip
          bizim tarafimizda calismak ve stop periyodik olarak
          guncellenmek zorunda.

          Bu metod olmadan sistem backtest'te takip stopuyla, canlida
          SABIT stopla islem yapardi — ayni kodun her yerde ayni
          davranmasi sozlesmesinin (Bolum 9.3) sessiz ihlali.

        Returns:
            True: broker guncellemeyi kabul etti.
        """
        raise NotImplementedError

    @abstractmethod
    def connect(self) -> None:
        """Oturum ac. Idempotent olmali."""

    @abstractmethod
    def disconnect(self) -> None: ...

    @abstractmethod
    def get_quote(self, epic: str) -> Quote:
        """Anlik kotasyon.

        Bolum 7.3 kural 3: sinyal Alpaca/IEX ile uretilir, EMIR ONCESI
        brokerin anlik kotasyonu sorulur. Sinyal ve yurutme farkli kaynak.
        """

    @abstractmethod
    def place_order(self, request: OrderRequest) -> OrderResult: ...

    @abstractmethod
    def close_position(self, broker_deal_id: str, size: float | None = None) -> OrderResult: ...

    def get_closed_trade(self, broker_deal_id: str) -> ClosedTrade | None:
        """Kapanmis islemin GERCEKLESEN sonucu; bilinmiyorsa None.

        Varsayilan None doner: her broker bunu sunmaz. None donmesi
        "kayip" anlamina GELMEZ — cagiran taraf o zaman bilmedigini
        bilir ve UYDURMAK yerine bunu kayda gecirir.
        """
        return None

    @abstractmethod
    def get_positions(self) -> list[BrokerPosition]: ...

    @abstractmethod
    def get_working_orders(self) -> list[BrokerOrder]: ...

    @abstractmethod
    def cancel_order(self, broker_order_id: str) -> bool: ...

    @abstractmethod
    def get_account(self) -> AccountSnapshot: ...

    @abstractmethod
    def find_instrument(self, ticker: str) -> InstrumentInfo | None:
        """Ticker -> broker epic'i. Bulunamazsa None.

        Epic'i cozulemeyen sembol islem goremez; bu bir hata degil,
        evren filtresinin parcasidir.
        """

    def flatten_all(self) -> list[OrderResult]:
        """Tum pozisyonlari piyasa emriyle kapat (kill switch / /flatten)."""
        return [self.close_position(p.broker_deal_id) for p in self.get_positions()]
