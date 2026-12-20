"""Emir yonetimi (Bolum 14.2).

Dort kural, hepsi acidan ogrenilmis:

  1. IDEMPOTENCY: her emre benzersiz `dealReference`. "Ag hatasi sonrasi
     cift emir felakettir" — 2.000 $ hesapta cift pozisyon, risk limitini
     iki katina cikarir ve bunu kimse fark etmez.
  2. RETRY: exponential backoff, maks 3 deneme, sonra IPTAL (kuyruga
     degil). Kuyrukta bekleyen emir, fiyat degistikten sonra dolar ve
     artik gecerli olmayan bir tez uzerine pozisyon acar.
  3. BRACKET ZORUNLU: stop + take profit broker tarafinda. Reddedilirse
     POZISYON ACILMAZ. Lokal stop kullanilmaz — internet giderse ise yaramaz.
  4. KISMI DOLUMA DA STOP: yarim dolan pozisyon da korunmasiz kalmaz.
"""

from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime

from src.core.types import Direction, Quote, Signal
from src.execution.broker_base import (
    Broker,
    BrokerError,
    OrderNotSent,
    OrderRequest,
    OrderResult,
    OrderStatus,
    OrderType,
)
from src.utils.timeutils import now_utc

log = logging.getLogger(__name__)


def make_deal_reference(signal: Signal, size: float, attempt_key: str = "") -> str:
    """Deterministik, benzersiz emir referansi.

    Ayni sinyal + ayni boyut icin AYNI referans uretilir. Boylece bir
    yeniden deneme, brokerda ikinci bir emir olusturmaz — idempotency
    tam olarak budur.

    Capital.com dealReference alfanumerik ve sinirli uzunlukta.
    """
    raw = (
        f"{signal.ticker}|{signal.direction.value}|{signal.strategy}|"
        f"{signal.ts.isoformat()}|{size:.6f}|{attempt_key}"
    )
    digest = hashlib.sha256(raw.encode()).hexdigest()[:20]
    return f"RUKI{digest}".upper()


@dataclass
class ExecutionOutcome:
    """Bir emir girisiminin tam sonucu."""

    submitted: bool
    result: OrderResult | None
    request: OrderRequest | None
    attempts: int
    reason: str = ""
    quote_at_submit: Quote | None = None

    @property
    def is_filled(self) -> bool:
        return self.result is not None and self.result.has_position

    def __str__(self) -> str:
        if not self.submitted:
            return f"gonderilmedi: {self.reason}"
        if self.result is None:
            return f"sonuc yok: {self.reason}"
        return f"{self.result.status.value}: {self.result.filled_size} @ {self.result.filled_price}"


@dataclass
class OrderManagerConfig:
    max_retries: int = 3
    base_backoff_seconds: float = 0.5
    marketable_limit_offset_pct: float = 0.001
    bracket_required: bool = True
    order_type: OrderType = OrderType.MARKETABLE_LIMIT
    max_quote_deviation_pct: float = 0.02


class OrderManager:
    """Sinyali brokera giden emre cevirir — ve cevirmemesi gereken
    durumlarda cevirmez."""

    def __init__(self, broker: Broker, cfg: OrderManagerConfig, sleeper=time.sleep) -> None:
        self.broker = broker
        self.cfg = cfg
        self._sleep = sleeper
        self._submitted: dict[str, OrderResult] = {}

    def submit(
        self,
        signal: Signal,
        size: float,
        epic: str,
        verify_quote: bool = True,
    ) -> ExecutionOutcome:
        """Emri gonder.

        Args:
            verify_quote: Bolum 7.3 kural 3 — emir ANINDA fiyat brokerdan
                alinir. Sinyal Alpaca/IEX ile uretildi; brokerin kotasyonu
                cok farkliysa emir GONDERILMEZ.
        """
        if size <= 0:
            return ExecutionOutcome(False, None, None, 0, "pozisyon boyutu sifir")

        deal_ref = make_deal_reference(signal, size)

        # Idempotency: ayni referans daha once gonderildiyse tekrar gonderme.
        if deal_ref in self._submitted:
            prior = self._submitted[deal_ref]
            log.warning("emir zaten gonderilmis (%s), tekrar gonderilmiyor", deal_ref)
            return ExecutionOutcome(True, prior, None, 0, "idempotency: onceki sonuc dondu")

        entry_price = signal.entry_price
        quote: Quote | None = None
        if verify_quote:
            try:
                quote = self.broker.get_quote(epic)
            except BrokerError as exc:
                return ExecutionOutcome(False, None, None, 0, f"kotasyon alinamadi: {exc}")

            broker_price = quote.ask if signal.direction is Direction.LONG else quote.bid
            deviation = abs(broker_price - signal.entry_price) / signal.entry_price
            if deviation > self.cfg.max_quote_deviation_pct:
                return ExecutionOutcome(
                    False, None, None, 0,
                    f"broker fiyati {broker_price:.4f} sinyal fiyatindan %{deviation * 100:.2f} "
                    f"sapiyor (limit %{self.cfg.max_quote_deviation_pct * 100:.1f}) — emir gonderilmedi",
                    quote,
                )
            entry_price = broker_price

        limit_price = self._limit_price(signal.direction, entry_price)

        # Bracket zorunlu: stop ve hedef olmadan istek NESNESI bile kurulamaz
        # (OrderRequest.__post_init__ reddeder).
        try:
            request = OrderRequest(
                deal_reference=deal_ref,
                epic=epic,
                ticker=signal.ticker,
                direction=signal.direction,
                size=size,
                order_type=self.cfg.order_type,
                stop_price=signal.stop_price,
                take_profit=signal.target_price,
                limit_price=limit_price,
                metadata={
                    "strategy": signal.strategy,
                    "strategy_version": signal.strategy_version,
                    "confidence": signal.confidence,
                },
            )
        except ValueError as exc:
            return ExecutionOutcome(False, None, None, 0, f"gecersiz emir: {exc}")

        return self._submit_with_retry(request, quote)

    def _submit_with_retry(self, request: OrderRequest, quote: Quote | None) -> ExecutionOutcome:
        last_reason = ""
        for attempt in range(1, self.cfg.max_retries + 1):
            try:
                result = self.broker.place_order(request)
            except OrderNotSent as exc:
                # Istek kesin gonderilmedi: kosulsuz yeniden denemek guvenli.
                last_reason = f"broker hatasi: {exc}"
                log.warning("emir denemesi %d gonderilemedi: %s", attempt, exc)
                if attempt < self.cfg.max_retries:
                    self._sleep(self.cfg.base_backoff_seconds * (2 ** (attempt - 1)))
                continue
            except BrokerError as exc:
                last_reason = f"broker hatasi: {exc}"
                log.warning("emir denemesi %d basarisiz: %s", attempt, exc)
                # Emir brokere ULASMIS olabilir. Brokerda bu epic icin pozisyon
                # gorunuyorsa ya da okunamiyorsa SONUC BILINMIYOR: yeniden gonderme.
                # SON denemede de bakilir: iptal kararindan once emrin gitmedigi dogrulanmali.
                if self._may_have_been_placed(request):
                    return self._unknown_outcome(request, attempt, last_reason, quote)
                if attempt < self.cfg.max_retries:
                    self._sleep(self.cfg.base_backoff_seconds * (2 ** (attempt - 1)))
                continue
            except Exception as exc:  # noqa: BLE001 — orn. requests.Timeout: POST'tan sonra olabilir
                last_reason = f"sonuc bilinmiyor: {exc}"
                log.error("emir sonucu BILINMIYOR (deneme %d): %s", attempt, exc)
                return self._unknown_outcome(request, attempt, last_reason, quote)

            if result.status is OrderStatus.REJECTED:
                last_reason = result.reject_reason or "broker reddi"
                # Kalici redler (halted, bilinmeyen enstruman) tekrar denenmez ve
                # UCUSTAKI SAYILMAZ (submitted=False): emir kabul edilmedi.
                status_code = (result.raw or {}).get("status_code")
                server_side = isinstance(status_code, int) and status_code >= 500
                if not server_side and self._is_permanent_rejection(last_reason):
                    return ExecutionOutcome(False, result, request, attempt, last_reason, quote)
                log.warning("emir reddedildi (deneme %d): %s", attempt, last_reason)
                if attempt < self.cfg.max_retries:
                    self._sleep(self.cfg.base_backoff_seconds * (2 ** (attempt - 1)))
                continue

            self._submitted[request.deal_reference] = result
            if result.is_partial:
                # Kural 4: kismi dolan pozisyona da stop. Bracket emirle
                # gonderildigi icin broker stopu zaten dolan miktara uygular;
                # burada dogruluyoruz.
                self._verify_protection(result, request)
            return ExecutionOutcome(True, result, request, attempt, "", quote)

        # Kural 2: 3 deneme sonrasi IPTAL — kuyruga alinmaz.
        return ExecutionOutcome(
            False, None, request, self.cfg.max_retries,
            f"{self.cfg.max_retries} deneme sonrasi iptal edildi: {last_reason}",
            quote,
        )

    def _may_have_been_placed(self, request: OrderRequest) -> bool:
        """Brokerda bu epic icin pozisyon var mi? Okunamazsa True (bilmiyoruz)."""
        try:
            return any(p.epic == request.epic for p in self.broker.get_positions())
        except Exception as exc:  # noqa: BLE001
            log.error("yeniden deneme oncesi pozisyonlar okunamadi: %s", exc)
            return True

    @staticmethod
    def _unknown_outcome(
        request: OrderRequest, attempt: int, reason: str, quote: Quote | None
    ) -> ExecutionOutcome:
        """Sonucu bilinmeyen emir: submitted=True + PENDING => orkestrator ucustaki
        kilidi kurar, benimseme/mutabakat cozer. Yeniden GONDERILMEZ."""
        result = OrderResult(request.deal_reference, OrderStatus.PENDING, reject_reason=reason)
        return ExecutionOutcome(True, result, request, attempt, reason, quote)

    def _verify_protection(self, result: OrderResult, request: OrderRequest) -> None:
        """Dolan pozisyonun brokerda stop'u var mi (Bolum 24 kabul kriteri)."""
        try:
            positions = self.broker.get_positions()
        except BrokerError:
            log.error("koruma dogrulanamadi: pozisyonlar okunamiyor")
            return
        for pos in positions:
            if pos.broker_deal_id == result.broker_deal_id and not pos.has_stop:
                log.critical(
                    "KORUMASIZ POZISYON: %s brokerda stop'suz gorunuyor — acil mudahale",
                    result.broker_deal_id,
                )

    def _limit_price(self, direction: Direction, reference_price: float) -> float | None:
        """Marketable limit: piyasa emri degil, ama dolmasi cok muhtemel.

        Bolum 14.2: "Limit emir tercih edilir; agresif giris gerekiyorsa
        marketable limit, PIYASA EMRI DEGIL." Piyasa emri, spread genisken
        gelen dolumu kabul etmek demektir.
        """
        if self.cfg.order_type is OrderType.MARKET:
            return None
        offset = reference_price * self.cfg.marketable_limit_offset_pct
        return reference_price + direction.sign * offset

    @staticmethod
    def _is_permanent_rejection(reason: str) -> bool:
        lowered = (reason or "").lower()
        return any(
            token in lowered
            for token in ("halted", "bilinmeyen enstruman", "unknown", "not tradeable", "market closed", "insufficient")
        )

    def close(self, broker_deal_id: str, size: float | None = None) -> OrderResult:
        return self.broker.close_position(broker_deal_id, size)

    def flatten_all(self) -> list[OrderResult]:
        """Tum pozisyonlari kapat (/flatten, kill switch)."""
        return self.broker.flatten_all()
