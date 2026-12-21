"""KENDI PAPER MOTORUMUZ (Bolum 15.3) — ZORUNLU.

Bu modulun varlik sebebi tek bir gozlemdir:

  "Capital.com demo hesabi gercegi gostermez. Demo tarafinda dolumlar
   fiilen istenen fiyatta deterministik gerceklesiyor; slipaj ve kismi
   dolumlar simule edilerek yok sayiliyor. Yani Capital.com demo'da
   sistem harika gorunecek, canlida daha kotu calisacak."

Iki katmanli dogrulama (Bolum 15.3):

  | Katman              | Amac                          | Karar yetkisi   |
  |---------------------|-------------------------------|-----------------|
  | KENDI paper motoru  | gercekci slipaj/spread/kismi  | ASIL KARAR      |
  | Capital.com demo    | API entegrasyonu, kopma       | PnL'ine BAKILMAZ|

Config'de yazili: `trust_capital_demo_pnl: false`

Backtest motorundan farki: paper motor CANLI VERI uzerinde, gercek
zamanda, gercek broker arayuzuyle (mock veya demo) calisir. Backtest
gecmisi tarar; paper motor bugunu yasar.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from src.backtest.metrics import BacktestMetrics, TradeRecord, compute_metrics
from src.config.schema import RukiConfig
from src.core.types import Direction, Signal
from src.cost.model import CostModel
from src.cost.realized import RealizedCostTracker, SlippageObservation
from src.execution.broker_base import Broker, OrderStatus
from src.execution.order_manager import ExecutionOutcome, OrderManager
from src.risk.engine import RiskDecision
from src.risk.limits import OpenPosition, PortfolioState
from src.utils.timeutils import now_utc, to_market

log = logging.getLogger(__name__)


@dataclass
class PaperPosition:
    """Paper motorunda acik pozisyon."""

    signal: Signal
    size: float
    requested_size: float
    entry_price: float
    expected_price: float
    entry_ts: datetime
    stop: float
    target: float
    sector: str | None
    broker_deal_id: str | None
    entry_cost: float
    spread_cost: float
    risk_decision: RiskDecision | None = None

    currency: str = "USD"
    chf_rate_open: float | None = None
    """Giris anindaki CHF kuru — VERGI ICIN ZORUNLU (Bolum 21.3).

    Kuru sonradan hesaplamak yanlistir: vergi acisindan gecerli olan
    ISLEM ANINDAKI kurdur ve o an gecince tam olarak bilinemez. Bir
    vergi denetiminde "sonradan tahmin ettim" savunulabilir degildir.
    """

    @property
    def notional(self) -> float:
        return abs(self.size * self.entry_price)

    @property
    def entry_slippage(self) -> float:
        """Aleyhimize kayma pozitif."""
        return (self.entry_price - self.expected_price) * self.signal.direction.sign

    @property
    def is_partial(self) -> bool:
        return self.size < self.requested_size - 1e-9


@dataclass
class PaperEngineState:
    equity: float
    peak_equity: float
    realized_pnl_today: float = 0.0
    realized_pnl_week: float = 0.0
    trades_this_week: int = 0
    positions: dict[str, PaperPosition] = field(default_factory=dict)
    closed: list[TradeRecord] = field(default_factory=list)
    equity_curve: list[float] = field(default_factory=list)
    calibration_predictions: list[float] = field(default_factory=list)
    calibration_outcomes: list[int] = field(default_factory=list)
    _day_key: object = None
    _week_key: object = None

    def roll_counters(self, at: datetime) -> None:
        """Gunluk/haftalik sayaclari ET islem gunu / ISO haftasi degisince sifirla.

        Backtest motoru (engine.py) sayaclari boyle sifirliyordu; canli
        yolda sifirlama YOKTU ve kumulatif zarar/islem sayisi sonunda her
        sinyali kalici reddettirirdi. Ilk cagri yalnizca isaretleri kurar.
        """
        local = to_market(at)
        day, week = local.date(), local.isocalendar()[:2]
        # YALNIZ ILERI: karisik saatlerde (cagiranin `at`i vs now_utc) anahtar
        # geri donup sayaclari silmesin.
        if self._day_key is None or day > self._day_key:
            if self._day_key is not None:
                self.realized_pnl_today = 0.0
            self._day_key = day
        if self._week_key is None or week > self._week_key:
            if self._week_key is not None:
                self.realized_pnl_week = 0.0
                self.trades_this_week = 0
            self._week_key = week

    def to_portfolio_state(
        self,
        cfg: RukiConfig,
        at: datetime,
        margin_rate_for: Callable[[str, float], float] | None = None,
    ) -> PortfolioState:
        """`margin_rate_for(ticker, default)` enstruman marjini verir (orn. kripto %50);
        verilmezse her pozisyon icin default_margin_rate kullanilir."""
        self.roll_counters(at)
        default_rate = cfg.risk.default_margin_rate
        rate_of = margin_rate_for or (lambda _t, d: d)
        return PortfolioState(
            equity=self.equity,
            peak_equity=self.peak_equity,
            positions=[
                OpenPosition(
                    p.signal.ticker, p.signal.direction, p.size, p.entry_price,
                    p.stop, p.sector, p.entry_ts, rate_of(p.signal.ticker, default_rate),
                )
                for p in self.positions.values()
            ],
            realized_pnl_today=self.realized_pnl_today,
            realized_pnl_week=self.realized_pnl_week,
            trades_this_week=self.trades_this_week,
            as_of=at,
        )


class PaperEngine:
    """Gercekci paper islem motoru.

    Emirleri GERCEK broker arayuzune (mock veya Capital.com demo)
    gonderir; farki, PnL'i kendi olcumleriyle tutmasi ve dolum
    kalitesini surekli denetlemesidir.
    """

    def __init__(
        self,
        config: RukiConfig,
        broker: Broker,
        order_manager: OrderManager,
        cost_tracker: RealizedCostTracker | None = None,
        position_store=None,  # noqa: ANN001 — PositionStore | None
        trade_store=None,  # noqa: ANN001 — TradeStore | None
        on_trade_closed=None,  # noqa: ANN001 — Callable[[PaperPosition, TradeRecord], None]
        pnl_to_account: Callable[[float, PaperPosition], float] | None = None,
        on_state_change: Callable[[], None] | None = None,
    ) -> None:
        self.config = config
        self.broker = broker
        self.orders = order_manager
        # KALICILIK ENJEKTE EDILIR, ICERIDE KURULMAZ.
        #
        # Backtest ve testler ayni motoru kullanir; motorun kendi
        # basina veritabanina yazmasi, binlerce sanal islemi gercek
        # pozisyon tablosuna dokerdi. Yalnizca canli yol depo gecirir.
        self.positions_store = position_store
        # KAPANMIS ISLEM DEFTERI — ogrenmenin tek girdisi.
        #
        # Kapanan islemler yalnizca `state.closed` listesinde, yani
        # SURECIN BELLEGINDE tutuluyordu ve her yeniden baslatmada yok
        # oluyordu. `src/reflect/` katmaninin tamami (taksonomi, alfa
        # ayristirma, oruntu kumeleme, karsi-olgusal analiz) kapanmis
        # islemleri okur — sifir islemle hicbiri calisamaz.
        #
        # Yani sistem "ogrenmiyor" degildi, OGRENECEK VERISI YOKTU ve
        # bu, kodun hicbir yerinde hata vermiyordu.
        self.trades_store = trade_store
        # Kapanis kancasi: orkestrator bunu islem analizine baglar.
        # Motor analizi KENDI YAPMAZ — backtest binlerce sanal islem
        # uretir ve her birini siniflandirmak hem yavas hem anlamsiz
        # olurdu (siniflandirma CANLI yurutme verisini okur).
        self.on_trade_closed = on_trade_closed
        # PARA BIRIMI: TradeRecord.pnl_usd ENSTRUMAN biriminde (USD) tutulur;
        # ozkaynak/sayaclar HESAP biriminde (CHF). Donusturucu enjekte edilir;
        # None = ozdeslik (backtest/mock: tek para birimi).
        self.pnl_to_account = pnl_to_account
        # Risk durumu kaliciligi icin kanca (acilis/kapanis/sahiplenme sonrasi).
        self.on_state_change = on_state_change
        # Brokerda zaten kapanmis pozisyonun gerceklesen cikis fiyati cozucusu
        # (position -> (fiyat, kaynak)); orkestrator enjekte eder.
        self.exit_price_resolver = None
        # Onay seviyesi olmayan (FILLED ama fiyatsiz) GIRIS dolumunun
        # gerceklesen fiyat cozucusu: (ticker, broker_deal_id) -> fiyat | None.
        # Orkestrator enjekte eder; backtest/mock yolunda None kalir.
        self.entry_price_resolver = None
        self.cost_model = CostModel(config.cost)
        self.costs = cost_tracker or RealizedCostTracker(config.cost)
        self.state = PaperEngineState(
            equity=config.capital.initial_equity_usd,
            peak_equity=config.capital.initial_equity_usd,
        )

    # ------------------------------------------------------------------

    def open_position(
        self,
        signal: Signal,
        decision: RiskDecision,
        epic: str,
        sector: str | None = None,
        estimated_cost: float = 0.0,
        spread_cost: float = 0.0,
        atr: float | None = None,
    ) -> ExecutionOutcome:
        """Onaylanmis bir sinyali pozisyona cevirir.

        Risk motoru ONAY VERMEDIYSE cagrilmasi hatadir; savunma olarak
        burada da kontrol edilir (savunmali derinlik).
        """
        if not decision.approved or decision.size is None:
            raise ValueError("risk motoru onaylamadan pozisyon acilamaz")
        if signal.ticker in self.state.positions:
            raise ValueError(f"{signal.ticker} icin zaten acik pozisyon var")

        requested = decision.size.size
        outcome = self.orders.submit(signal, requested, epic)

        if not outcome.is_filled:
            log.info("%s emri dolmadi: %s", signal.ticker, outcome)
            return outcome

        result = outcome.result
        assert result is not None
        fill_price = result.filled_price
        if not fill_price and self.entry_price_resolver is not None:
            try:
                resolved = self.entry_price_resolver(signal.ticker, result.broker_deal_id)
                fill_price = float(resolved) if resolved else None
            except Exception:  # noqa: BLE001 — cozulemezse asagidaki geri dusus
                log.exception("%s gerceklesen giris fiyati cozulemedi", signal.ticker)
                fill_price = None
        # Fiyat OLCULMEDIYSE sinyal fiyati yazilir ama kayma gozlemi
        # KAYDEDILMEZ: uydurma bir "0 kayma" gercek kayma olcumunu kirletir.
        price_measured = bool(fill_price)
        if not fill_price:
            log.warning(
                "%s dolumunda fiyat yok — giris fiyati olarak sinyal fiyati yazildi, "
                "kayma gozlemi atlandi", signal.ticker,
            )
            fill_price = signal.entry_price
        filled = result.filled_size

        position_ts = now_utc()
        position = PaperPosition(
            signal=signal,
            size=filled,
            requested_size=requested,
            entry_price=fill_price,
            expected_price=signal.entry_price,
            entry_ts=position_ts,
            stop=signal.stop_price,
            target=signal.target_price,
            sector=sector,
            broker_deal_id=result.broker_deal_id,
            entry_cost=estimated_cost,
            spread_cost=spread_cost,
            risk_decision=decision,
            currency=self.config.capital.trading_currency,
            chf_rate_open=self._chf_rate(position_ts.date()),
        )
        self.state.positions[signal.ticker] = position
        self.state.roll_counters(now_utc())
        self.state.trades_this_week += 1
        self._persist(position, epic)
        self._state_changed()

        # Bolum 13.4: gerceklesen slipaj HER (fiyati olculmus) dolumda olculur.
        if price_measured:
            self.costs.record(
                SlippageObservation(
                    strategy=signal.strategy,
                    ticker=signal.ticker,
                    regime=signal.regime.value,
                    ts=position.entry_ts,
                    expected_price=signal.entry_price,
                    filled_price=fill_price,
                    size=filled,
                    direction=signal.direction,
                    modeled_cost_usd=max(estimated_cost, 1e-9),
                )
            )

        if position.is_partial:
            log.warning(
                "%s KISMI DOLUM: istenen %.4f, dolan %.4f — stop yine de brokerda",
                signal.ticker, requested, filled,
            )
        return outcome

    def adopt_position(
        self,
        signal: Signal,
        broker_position,  # noqa: ANN001 — BrokerPosition
        decision: RiskDecision | None = None,
        sector: str | None = None,
        estimated_cost: float = 0.0,
        spread_cost: float = 0.0,
        entry_ts: datetime | None = None,
        count_trade: bool = True,
    ) -> None:
        """Brokerde olusmus ama yerelde olmayan pozisyonu SAHIPLENIR.

        NEDEN GEREKLI: emir "pending" donup SONRADAN dolabilir.
        `open_position` yalnizca ANINDA dolan emri kaydeder; gecikmeli
        dolan emir brokerde pozisyona donusur ama yerelde hicbir iz
        birakmaz. Sonucu ucludur ve ucu de kotudur:

          - mutabakat her turda "ghost_position" diye kritik alarm uretir
          - pozisyon YONETILMEZ: takip stopu calismaz, sure bazli cikis
            tetiklenmez — yani pozisyon sahipsiz kalir
          - sembol ucustaki emir kilidinde takili kalir

        FIYAT VE STOP BROKERDEN ALINIR, sinyalden DEGIL: gerceklesen
        dolum fiyati sinyalin bekledigi fiyat degildir ve pozisyonu
        beklenen fiyatla kaydetmek, ilk andan itibaren yanlis PnL ve
        yanlis risk hesabi demektir.

        `entry_ts` de AYNI SEBEPLE disaridan gelebilir. Onceden burada
        her zaman `now_utc()` yaziliyordu ve bu, kurtarilan her
        pozisyonun TUTMA SAATINI SIFIRLIYORDU:

            pozisyon 10 Eylul 14:17'de acildi, penceresi 5 gun
            surec 11 Eylul'de yeniden baslar -> giris saati 11 Eylul olur
            surec 12 Eylul'de yeniden baslar -> giris saati 12 Eylul olur

        Gunluk yeniden baslatan bir sistemde 5 gunluk pencere ASLA
        dolmaz; sure bazli cikis sessizce olu kalir. Ayni sebeple
        finansman maliyeti ve islem defterindeki tutma suresi de
        oldugundan kisa yazilirdi.

        Gercek acilis saati `positions` tablosunda zaten duruyordu
        (`opened_at`, upsert'te KORUNUR) — yalnizca okunmuyordu.
        """
        if signal.ticker in self.state.positions:
            return

        position_ts = entry_ts or now_utc()
        self.state.positions[signal.ticker] = PaperPosition(
            signal=signal,
            size=broker_position.size,
            requested_size=broker_position.size,
            entry_price=broker_position.entry_price,
            expected_price=signal.entry_price,
            entry_ts=position_ts,
            # Stop/hedef brokerde ne ise O: bracket emri orada yasiyor
            # ve yerel kayit onunla ayni seyi soylemeli.
            stop=broker_position.stop_price or signal.stop_price,
            target=broker_position.take_profit or signal.target_price,
            sector=sector,
            broker_deal_id=broker_position.broker_deal_id,
            entry_cost=estimated_cost,
            spread_cost=spread_cost,
            risk_decision=decision,
            currency=self.config.capital.trading_currency,
            chf_rate_open=self._chf_rate(position_ts.date()),
        )
        self.state.roll_counters(now_utc())
        # `count_trade=False`: acilista kurtarilan pozisyon, geri yuklenen
        # haftalik sayaca ZATEN dahildir — ikinci kez sayilmaz.
        if count_trade:
            self.state.trades_this_week += 1
        self._persist(self.state.positions[signal.ticker], getattr(broker_position, "epic", None))
        self._state_changed()
        log.info(
            "%s pozisyonu sahiplenildi: %.4f @ %.2f (deal %s)",
            signal.ticker, broker_position.size, broker_position.entry_price,
            broker_position.broker_deal_id,
        )

    def _persist(self, position, epic: str | None) -> None:  # noqa: ANN001
        if self.positions_store is not None:
            self.positions_store.save(position, epic)

    def close_position(
        self, ticker: str, reason: str = "manual", price: float | None = None,
        skip_broker: bool = False,
    ) -> TradeRecord | None:
        """Pozisyonu kapat ve islem kaydini uret.

        `skip_broker`: pozisyon BROKERDA ZATEN KAPANMISSA kullanilir —
        stop veya hedef tetiklendiginde oldugu gibi. O durumda broker
        tarafina kapatma emri gondermek, var olmayan bir deal'i
        kapatmaya calismaktir: en iyi ihtimalle hata doner, en kotu
        ihtimalle baska bir pozisyonu etkiler. Yerel defter kapanir,
        brokere DOKUNULMAZ.
        """
        position = self.state.positions.get(ticker)
        if position is None:
            return None

        exit_price = price
        if position.broker_deal_id and not skip_broker:
            result = self.orders.close(position.broker_deal_id)
            if result.status is OrderStatus.FILLED:
                if result.filled_price:
                    exit_price = result.filled_price
            else:
                # Kapatma dolmadi. Pozisyon brokerda HALA aciksa yerelde
                # 'kapandi' yazmak izlenmeyen hayalet pozisyon uretir:
                # kayit/silme YAPMA, cagirana hata ver (dongu yakalar).
                # Brokerda artik yoksa (stop/hedef/flatten) yerel kapanir.
                try:
                    hala_acik = any(
                        p.broker_deal_id == position.broker_deal_id
                        for p in self.broker.get_positions()
                    )
                except Exception as exc:  # noqa: BLE001 — bilmiyorsak kapatmayiz
                    raise RuntimeError(
                        f"{ticker} kapatma dolmadi ({result.status.value}) ve "
                        f"broker pozisyonu dogrulanamadi: {exc}"
                    ) from exc
                if hala_acik:
                    raise RuntimeError(
                        f"{ticker} kapatma dolmadi ({result.status.value}: "
                        f"{result.reject_reason}) — pozisyon brokerda acik"
                    )
                # Brokerda kapanmis; onay bir fiyat tasiyorsa (PENDING ama seviyeli)
                # o, bu kapanisin kendi fiyatidir.
                if exit_price is None and result.filled_price:
                    exit_price = result.filled_price
        # Cikis fiyati hala bilinmiyorsa (FILLED ama onay seviyesi yok, ya da
        # brokerda zaten kapanmis): girisi cikis saymak (PnL 0) yerine
        # mutabakatin kullandigi GERCEKLESEN fiyat (enjekte edilir).
        if exit_price is None and self.exit_price_resolver is not None:
            try:
                exit_price = float(self.exit_price_resolver(position)[0])
            except Exception:  # noqa: BLE001 — cozulemezse eski geri dusus
                log.exception("%s gerceklesen cikis fiyati cozulemedi", ticker)
        if exit_price is None:
            exit_price = position.entry_price

        # Baglam, PnL islenmeden ONCE olculur: "islem acilirken hesap
        # neredeydi" sorusunun cevabi, o islemin kendi sonucunu iceren
        # bir ozkaynak degeri OLAMAZ.
        equity_at_open = self.state.equity
        peak = self.state.peak_equity or equity_at_open
        drawdown_at_open = max(0.0, (peak - equity_at_open) / peak) if peak > 0 else 0.0

        record = self._record(position, exit_price, reason)
        self.state.closed.append(record)
        pnl_account = self._to_account(record.pnl_usd, position)
        self.state.equity += pnl_account
        self.state.roll_counters(now_utc())
        self.state.realized_pnl_today += pnl_account
        self.state.realized_pnl_week += pnl_account
        self.state.peak_equity = max(self.state.peak_equity, self.state.equity)
        self.state.equity_curve.append(self.state.equity)

        # Kalibrasyon kaydi (Bolum 12.3a): tahmin vs gerceklesen.
        self.state.calibration_predictions.append(position.signal.confidence)
        self.state.calibration_outcomes.append(1 if record.pnl_usd > 0 else 0)

        # KALICI DEFTERE YAZ — pozisyon bellekten silinmeden ONCE.
        #
        # Sira onemli: `position` nesnesi gerekceyi, giris maliyetini,
        # kur kaydini ve risk kararini tasiyor; silindikten sonra hicbiri
        # geri gelmez.
        if self.on_trade_closed is not None:
            # ANALIZ KANCASI — pozisyon bellekten silinmeden ONCE.
            # Siniflandirma `position` uzerindeki giris baglamini
            # (slipaj, kismi dolum, risk karari) okur; silindikten
            # sonra hicbiri geri gelmez.
            try:
                self.on_trade_closed(position, record)
            except Exception:  # noqa: BLE001 — analiz islemi bozmaz
                log.exception("islem kapanis kancasi patladi")

        if self.trades_store is not None:
            self.trades_store.save(
                position=position,
                record=record,
                equity_at_open=equity_at_open,
                leverage_used=(
                    position.notional / equity_at_open if equity_at_open > 0 else 0.0
                ),
                drawdown_at_open=drawdown_at_open,
                chf_rate_close=self._chf_rate(now_utc().date()),
            )

        del self.state.positions[ticker]
        if self.positions_store is not None:
            self.positions_store.mark_closed(ticker, position.broker_deal_id)
        self._state_changed()
        return record

    def _to_account(self, pnl: float, position: PaperPosition) -> float:
        if self.pnl_to_account is None:
            return pnl
        try:
            return float(self.pnl_to_account(pnl, position))
        except Exception:  # noqa: BLE001 — cevrilemezse ozdeslik (olculmemis kur uydurulmaz)
            log.exception("%s PnL hesap birimine cevrilemedi — ozdeslik kullanildi",
                          position.signal.ticker)
            return pnl

    def _state_changed(self) -> None:
        if self.on_state_change is None:
            return
        try:
            self.on_state_change()
        except Exception:  # noqa: BLE001 — kalicilik hatasi islemi bozmaz
            log.exception("risk durumu kaydedilemedi")

    def mark_to_market(self, prices: dict[str, float]) -> float:
        """Acik pozisyonlari guncel fiyatla degerle; ozkaynak egrisini isle."""
        unrealized = sum(
            (prices[t] - p.entry_price) * p.signal.direction.sign * p.size
            for t, p in self.state.positions.items()
            if t in prices
        )
        marked = self.state.equity + unrealized
        self.state.peak_equity = max(self.state.peak_equity, marked)
        self.state.equity_curve.append(marked)
        return marked

    def check_exits(self, prices: dict[str, float]) -> list[TradeRecord]:
        """Stop/hedef tetiklemesi.

        Gercek brokerda bracket emri bunu broker tarafinda yapar; burada
        yerel takip, brokerin yaptigini DOGRULAMAK icin. Ikisi ayrisirsa
        mutabakat yakalar.
        """
        out: list[TradeRecord] = []
        for ticker, pos in list(self.state.positions.items()):
            price = prices.get(ticker)
            if price is None:
                continue
            is_long = pos.signal.direction is Direction.LONG
            if (price <= pos.stop) if is_long else (price >= pos.stop):
                record = self.close_position(ticker, "stop", pos.stop)
            elif (price >= pos.target) if is_long else (price <= pos.target):
                record = self.close_position(ticker, "target", pos.target)
            else:
                continue
            if record:
                out.append(record)
        return out

    def _chf_rate(self, when) -> float | None:  # noqa: ANN001
        """Islem anindaki CHF kuru (Bolum 21.3).

        Kur alinamazsa None doner ve islem "kur kaydi eksik" olarak
        raporlanir — UYDURMA BIR KUR YAZILMAZ, cunku yanlis kur yanlis
        vergi beyanidir.
        """
        base = self.config.capital.trading_currency
        target = self.config.capital.base_currency
        if base == target:
            return 1.0
        try:
            from src.data.fx import rate_for

            return rate_for(when, base, target)
        except Exception as exc:  # noqa: BLE001 — kur hatasi islemi durdurmaz
            log.warning("CHF kuru alinamadi (%s): %s", when, exc)
            return None

    def _record(self, position: PaperPosition, exit_price: float, reason: str) -> TradeRecord:
        holding_days = max(0.0, (now_utc() - position.entry_ts).total_seconds() / 86400)
        gross = (exit_price - position.entry_price) * position.signal.direction.sign * position.size
        financing = self.cost_model.financing_cost(
            position.notional, holding_days, position.signal.direction
        )
        borrow = self.cost_model.borrow_cost(
            position.notional, holding_days, position.signal.direction
        )
        total_cost = position.entry_cost + financing + borrow
        return TradeRecord(
            ticker=position.signal.ticker,
            strategy=position.signal.strategy,
            regime=position.signal.regime.value,
            direction=position.signal.direction.value,
            pnl_usd=gross - total_cost,
            entry_price=position.entry_price,
            exit_price=exit_price,
            size=position.size,
            holding_days=holding_days,
            cost_usd=total_cost,
            spread_usd=position.spread_cost,
            exit_reason=reason,
            confidence=position.signal.confidence,
            opened_at=position.entry_ts,
            closed_at=now_utc(),
        )

    # ------------------------------------------------------------------

    def metrics(self) -> BacktestMetrics:
        curve = self.state.equity_curve or [self.config.capital.initial_equity_usd]
        days = 1.0
        if self.state.closed:
            first = min(t.opened_at for t in self.state.closed if t.opened_at)
            last = max(t.closed_at for t in self.state.closed if t.closed_at)
            days = max((last - first).total_seconds() / 86400, 1.0)
        return compute_metrics(
            self.state.closed, curve, self.config.capital.initial_equity_usd, days
        )

    def divergence_vs_backtest(self, backtest_metrics: BacktestMetrics) -> dict:
        """Backtest ile paper arasindaki sapma (Faz 3 kapisi).

        Kapi: sapma < %20 (validation.max_backtest_paper_divergence).
        Sapma buyukse sorun kodda degil MALIYET/SLIPAJ MODELINDEDIR ve
        kaldirac acilmadan once o duzeltilir (Bolum 22, Faz 4->5 kapisi).
        """
        paper = self.metrics()
        limit = self.config.validation.max_backtest_paper_divergence

        def rel(a: float, b: float) -> float:
            return abs(a - b) / abs(b) if abs(b) > 1e-9 else (0.0 if abs(a) < 1e-9 else 1.0)

        pf_div = rel(paper.profit_factor, backtest_metrics.profit_factor)
        ret_div = rel(paper.total_return_pct, backtest_metrics.total_return_pct)
        worst = max(pf_div, ret_div)
        return {
            "profit_factor_divergence": round(pf_div, 4),
            "return_divergence": round(ret_div, 4),
            "worst_divergence": round(worst, 4),
            "limit": limit,
            "within_gate": worst <= limit,
            "paper_profit_factor": round(paper.profit_factor, 3),
            "backtest_profit_factor": round(backtest_metrics.profit_factor, 3),
        }

    def phase3_gate(self) -> tuple[bool, list[str]]:
        """Faz 3 kapisinin tam listesi (Bolum 22)."""
        m = self.metrics()
        failures: list[str] = []
        if m.trade_count < self.config.validation.min_paper_trades:
            failures.append(
                f"kapanmis islem {m.trade_count} < {self.config.validation.min_paper_trades}"
            )
        if m.profit_factor <= 1.3:
            failures.append(f"profit factor {m.profit_factor:.2f} <= 1.3")
        if m.max_drawdown_pct >= 0.08:
            failures.append(f"maks drawdown {m.max_drawdown_pct:.2%} >= %8")
        return (not failures, failures)
