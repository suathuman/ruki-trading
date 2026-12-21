"""Orkestratör — Ruki'nin ana dongusu (Bolum 4).

Zincir sirasi Bolum 4'un mimari semasindan birebir:

    GENIS TARAMA (ucretsiz veri, 300-500 sembol, 5 dk)
        -> en umut vaadeden 40 sembol
    DAR TAKIP (Capital.com WS, 40 enstruman)
        -> OZELLIK -> REJIM -> STRATEJI -> SINYAL BIRLESTIRME
        -> MALIYET FILTRESI (edge >= 3x maliyet)
        -> RISK MOTORU (MUTLAK VETO)  <- KILL SWITCH
        -> EMIR YURUTME + MUTABAKAT
        -> ISLEM DEFTERI (ex-ante gerekce) / TELEGRAM / DASHBOARD

ALTIN KURAL: risk motoru zincirin sonundadir ve mutlak veto yetkisine
sahiptir. Bu dosyada risk motorunu ATLAYAN hicbir kod yolu yoktur;
pozisyon acmanin tek yolu `RiskDecision.approved`dir.

Sistem piyasa KAPALIYKEN de calisir (Bolum 1): veri toplar, haber tarar,
gece isleri kosar. Islem yalnizca borsa acikken yapilir.
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import time
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from datetime import time as dtime
from datetime import timezone as _tz
from pathlib import Path

import pandas as pd

from src.backtest.paper_engine import PaperEngine
from src.config.loader import load_config
from src.config.schema import BrokerName, Environment, Regime, RukiConfig
from src.core.types import Direction, MarketContext, Rationale, Signal
from src.cost.filter import CostFilter
from src.cost.model import CostModel
from src.cost.realized import RealizedCostTracker
from src.data.calendar import MarketCalendar, get_calendar
from src.data.historical import load_candles
from src.data.quality import FeedHeartbeat
from src.data.quality import PRICE_OUTLIER, check_tick
from src.data.scanner import Scanner
from src.data.stream import MarketStream
from src.data.stream_client import CapitalStreamClient
from src.data.universe import Universe
from src.execution.broker_base import Broker, OrderStatus
from src.execution.instrument_map import InstrumentMap
from src.execution.mock_broker import MockBroker, MockMarket
from src.execution.position_store import PositionStore, snapshot_to_signal
from src.execution.trade_store import TradeStore
from src.execution.order_manager import OrderManager, OrderManagerConfig, OrderType
from src.execution.reconciler import LocalPosition, Reconciler
from src.features.indicators import decision_frame
from src.features.regime import detect_regime, ema_aligned
from src.monitoring.metrics import REGISTRY
from src.execution.fx_bridge import FxBridge
from src.monitoring.alerts import AlertLog, Severity
from src.monitoring.status import SystemStatus, format_positions
from src.reflect.rationale import seal_rationale
from src.reflect.snapshot import capture_snapshot
from src.risk.blackout import BlackoutChecker
from src.risk.engine import RiskEngine
from src.risk.killswitch import KillSwitch, Watchdog
from src.risk.limits import PortfolioState
from src.risk.sizing import calculate_size
from src.signals.aggregator import Abstention, SignalAggregator
from src.signals.calibration import evaluate_calibration
from src.strategies.base import Strategy, build_default_registry
from src.utils.timeutils import now_utc, to_market

log = logging.getLogger("ruki")

# GECICI kabul edilen hatalar: ag kesintileri, zaman asimlari.
# Bunlar islem sistemini durdurmaz; tekrar denenir.
#
# ConnectionError ozellikle onemli: Capital.com oturumu periyodik
# yenilenir ve uzak uc bazen baglantiyi kapatir. Bu rutin bir olaydir
# ve 2026-09-06'da tam olarak bu, sistemi bir gunlugune oldurdu.
TRANSIENT_ERRORS = (
    ConnectionError,
    TimeoutError,
    OSError,
)

MAX_CONSECUTIVE_ERRORS = 12
"""Bu kadar ust uste gecici hata artik 'gecici' degildir.

5 saniyelik tick'te ~1 dakikaya denk gelir: kisa bir ag kesintisini
atlatacak kadar uzun, gercek bir arizada gec kalmayacak kadar kisa.
"""

INFLIGHT_ORDER_TIMEOUT_SECONDS = 60.0
"""Gonderilmis ama dolmamis emir icin sembol kilidinin suresi.

Sure DOLUNCA kilit kendiliginden ACILMAZ; brokere sorulur (bkz.
`_has_inflight_order`). Bu deger yalnizca "artik sormaya deger" esigidir:
5 saniyelik tick'te her turda broker sorgusu yapmak gereksiz yuktur,
ama bir emrin dakikalarca sorulmadan beklemesi de sistemi kor birakir.
"""

HEARTBEAT_FILE = Path("data/heartbeat")


@dataclass
class InflightOrder:
    """Brokere gonderilmis ama henuz dolmamis emir.

    Sinyal ve karar SAKLANIR: emir sonradan dolarsa pozisyon, onu
    doguran GERCEK sinyalle sahiplenilir. Sonradan sentetik bir sinyal
    uretmek, gerekce muhurleme sozlesmesini (Bolum 17.1) delerdi —
    pozisyonun gerekcesi, sonucu bilmeden yazilmis olmalidir.
    """

    at: datetime
    signal: Signal
    decision: object
    sector: str | None
    estimated_cost: float
    spread_cost: float


@dataclass
class Candidate:
    """Genis taramadan cikan aday sembol."""

    ticker: str
    score: float
    sector: str | None
    context: MarketContext | None = None

    def __lt__(self, other: Candidate) -> bool:
        return self.score < other.score


# Basarisiz sure cikisini ayni ticker icin en sik bu aralikta yeniden dene.
_TIME_EXIT_RETRY_SECONDS = 900.0
# Suren bir sure-cikisi hatasi icin kritik alarmin yeniden hatirlatilma araligi.
_TIME_EXIT_REALERT_SECONDS = 6 * 3600.0


@dataclass
class OrchestratorState:
    equity: float
    peak_equity: float
    trades_this_week: int = 0
    realized_pnl_today: float = 0.0
    realized_pnl_week: float = 0.0
    last_scan_at: datetime | None = None
    last_reconcile_at: datetime | None = None
    last_error: str | None = None
    candidates: list[Candidate] = field(default_factory=list)
    calibration_predictions: list[float] = field(default_factory=list)
    calibration_outcomes: list[int] = field(default_factory=list)


class Orchestrator:
    """Sistemin ana dongusu ve tum bilesenlerinin sahibi."""

    def __init__(
        self,
        config: RukiConfig,
        broker: Broker | None = None,
        calendar: MarketCalendar | None = None,
        strategies: list[Strategy] | None = None,
    ) -> None:
        self.config = config
        self.calendar = calendar or get_calendar("NYSE")
        self.universe = Universe.from_yaml()
        self.sectors = {t: self.universe.sector_of(t) or "unknown" for t in self.universe.tickers}
        self.scanner = Scanner(config.universe, self.sectors)

        registry = build_default_registry()
        self.strategies = strategies or registry.enabled(config.strategies)
        self.strategy_regimes = {s.name: {r.value for r in s.active_regimes()} for s in registry.all()}

        # --- risk zinciri ---
        self.kill = KillSwitch(on_trigger=self._on_kill)
        self.risk = RiskEngine(config, BlackoutChecker(config.blackouts, self.calendar), self.kill)
        self.watchdog = Watchdog(config.monitoring.watchdog_timeout_seconds)

        # --- maliyet zinciri ---
        self.cost_model = CostModel(config.cost)
        self.cost_filter = CostFilter(self.cost_model, config.cost.min_edge_to_cost_ratio)

        # --- sinyal ---
        self.aggregator = SignalAggregator(
            config.signals.confluence_threshold,
            {name: entry.weight for name, entry in config.strategies.items()},
            # Beyan edilen rejimde kirpma yapilmasin (cifte ceza).
            strategy_regimes={s.name: set(s.active_regimes()) for s in registry.all()},
        )
        self.aggregator.assert_no_mute_strategies(
            {s.name: s.max_confidence() for s in self.strategies}
        )

        # --- yurutme ---
        self.broker = broker or self._build_broker()
        self.instruments = InstrumentMap(self.broker)

        # KALICI OLCUM yalnizca GERCEK broker yolunda.
        #
        # BROKER'DAN SONRA kurulur — ilk denemede once kurulmustu ve
        # `self.broker` henuz yoktu: AttributeError tum sistemi
        # dusurdu. Sira bir uslup tercihi degil bagimliliktir.
        #
        # Slipaj olcumleri simdiye kadar yalnizca bellekteydi ve her
        # yeniden baslatmada siliniyordu (`costs` tablosu bombostu).
        # Bedeli rapor degil KARAR: demo'nun maliyet kapisi 3.0'dan
        # 0.5'e "gercek slipaj olculunce geri alinmak uzere"
        # indirilmisti ve o sart, olcum kaydedilmedikce ASLA olusamaz.
        self.cost_tracker = RealizedCostTracker(
            config.cost,
            # IKI KOSUL BIRDEN:
            #   gercek broker  — backtest'in sanal dolumlari defteri kirletmesin
            #   config bayragi — `track_realized_slippage` kapatilabilir olmali
            #
            # Ilk surumde yalnizca broker tipine bakiyordum ve bayrak
            # yine okunmamis kaliyordu; `test_config_is_wired` yakaladi.
            # Config bir sey vaat ediyorsa kod onu OKUMALI — aksi
            # halde ayar kullaniciya yalan soyler.
            persist=(
                hasattr(self.broker, "stream_session")
                and config.cost.track_realized_slippage
            ),
        )
        self.orders = OrderManager(
            self.broker,
            OrderManagerConfig(
                max_retries=config.execution.max_order_retries,
                marketable_limit_offset_pct=config.execution.marketable_limit_offset_pct,
                bracket_required=config.execution.bracket_required,
                order_type=OrderType(config.execution.order_type),
            ),
        )
        # KALICILIK yalnizca GERCEK broker yolunda. Mock broker ve
        # backtest sanal islem uretir; onlari gercek pozisyon tablosuna
        # yazmak defteri kullanilamaz hale getirirdi.
        self.position_store = PositionStore() if hasattr(self.broker, "stream_session") else None
        # ISLEM DEFTERI — POZISYON DEPOSUYLA AYNI KAPIDAN GECER.
        #
        # Ilk yazimda bu kapi UNUTULDU ve sonucu aninda gorundu: test
        # suiti orkestratoru kuruyor, testlerdeki sanal AAPL islemleri
        # gercek `trades` tablosuna dustu (environment=paper, 2 satir).
        # Kendi yorumumda uyardigim kirliligi kendim urettim.
        #
        # Reflect bu defteri okuyup ders cikaracak; icine sanal islem
        # karismasi, uydurma bir dersi olculmus gibi gosterirdi. Kapi
        # `position_store` ile ayni: yalnizca gercek broker yolunda.
        self.trade_store = (
            TradeStore(environment=config.environment.value)
            if hasattr(self.broker, "stream_session") else None
        )
        self.paper = PaperEngine(
            config, self.broker, self.orders, self.cost_tracker,
            position_store=self.position_store,
            trade_store=self.trade_store,
            on_trade_closed=self._classify_closed_trade,
        )
        self.paper.exit_price_resolver = self._realized_exit_price
        self.paper.entry_price_resolver = self._broker_entry_price
        # ALARM DEFTERI — Telegram'in yerine.
        #
        # Sistem otonom calisir ve kullanici sisteme GIRIP kontrol eder.
        # O akista bir bildirimin gonderilmis olmasi yetmez, GORULEBILIR
        # olmasi gerekir: gece 3'te tetiklenen bir kill switch, binlerce
        # satirlik logun icinde kaybolur.
        #
        # Defter kalicidir ve okundu bilgisi tutar; onaylanmamis kritik
        # alarmlar kullanici gorene kadar bekler.
        self.notifier = AlertLog()

        # PARA BIRIMI KOPRUSU. Hesap para birimi brokerden gelir;
        # bilinene kadar USD varsayilir ve ilk hesap okumasinda
        # duzeltilir (bkz. _refresh_account_currency).
        self.fx = FxBridge(account_currency="USD")

        # Kazanc surprizi kitabi tembel yuklenir.
        # None = henuz denenmedi, False = yuklenemedi (tekrar deneme).
        self._surprises = None

        # Iceriden alim kitabi GUNLUK yeniden hesaplanir: pencere kayan
        # 90 gundur, yani dunun cevabi bugun gecerli degildir.
        self._insider = None
        self._insider_day: date | None = None
        self._insider_stamp: float | None = None
        """Veri dosyasinin son degisim zamani.

        Gun bazli tazeleme, verinin GUN ICINDE geldigi bir sistemde
        yanlis olcudur — bakim 08:11'de bitiyor, kitap 02:12'de
        hesaplanmisti."""

        # Kazanc takvimi GUNLUK tazelenir: sirketler tarihi degistirir.
        self._earnings_cal_day: date | None = None
        self._load_event_calendar()

        # GUNLUK SINYAL SAYACI — `max_signals_per_day` icin.
        #
        # Ayar config'te TANIMLIYDI ve kodda HIC OKUNMUYORDU. Evren
        # 195 sembolken fark edilmezdi (zaten gunde 0-2 sinyal
        # cikiyordu); 740 sembolle bu gercek bir kapi.
        #
        # NEDEN GEREKLI: anormal bir gun (piyasa cokusu, veri hatasi,
        # yeni bir stratejinin beklenmedik davranisi) onlarca sinyal
        # uretebilir. Risk motoru her birini AYRI AYRI degerlendirir ve
        # hicbiri tek basina limiti asmaz — ama toplami asar. Gunluk
        # sayac, "her biri makul, toplami felaket" durumunu engeller.
        self._signals_today = 0
        self._signals_day: date | None = None
        # Basarisiz sure cikislari: ticker -> son deneme zamani. Her taramada
        # brokere tekrar vurmayi ve her seferinde alarm gondermeyi onler.
        self._time_exit_failed: dict[str, datetime] = {}
        self._time_exit_alerted: dict[str, datetime] = {}

        # Broker'in REDDETTIGI takip stopu degerleri (ticker -> deger).
        # Ayni degeri her tikte yeniden sormak, brokerin cevabini cevap
        # saymamaktir; bkz. `_maintain_trailing_stops`.
        self._rejected_stops: dict[str, float] = {}

        # SUE arama penceresi, STRATEJININ kendi ayarindan gelir.
        #
        # Sabit yazmak sessiz bir uyusmazlik uretiyordu: strateji 7 gun
        # kabul ederken orkestrator yalnizca 3 gun geriye bakiyordu ve
        # aradaki adaylar hic gorulmuyordu. Ayari degistiren kisi
        # "neden hala sinyal yok" diye stratejiye bakardi; sorun
        # orkestratorde olurdu.
        self._max_days_since_filing = max(
            (int(getattr(s.params, "max_days_since_filing", 0)) for s in self.strategies),
            default=3,
        )

        # Islem penceresi gecis takibi: kapali -> acik gecisinde
        # tarama zorlanir ki acilis dakikalari kacmasin.
        self._was_tradeable = False

        # Ust uste gecici hata sayaci. Basarili bir tick sifirlar.
        self._consecutive_errors = 0

        # Gonderilmis ama dolmamis emirler: sembol -> InflightOrder.
        # Ayni sinyal icin ikinci bir emir gitmesini engeller ve emir
        # sonradan dolarsa pozisyonun SAHIPLENILMESINI mumkun kilar —
        # bunun icin sinyalin kendisi saklanir, sonradan uydurulmaz.
        self._inflight_orders: dict[str, InflightOrder] = {}
        self.reconciler = Reconciler(self.broker, self.kill, on_alert=self.notifier.critical)

        self.state = OrchestratorState(
            equity=config.capital.initial_equity_usd,
            peak_equity=config.capital.initial_equity_usd,
        )
        self.feed = FeedHeartbeat("market_data", max_silence_seconds=config.data.max_staleness_seconds * 12)

        # --- CANLI KOTASYON AKISI (Bolum 7.1 KATMAN 2) ---
        self.stream, self.stream_client = self._build_stream()

        # Raporlar `reports()` ile okunur; komut isleyici yok (Telegram kaldirildi).
        self._running = False

    # ------------------------------------------------------------------
    # Kurulum
    # ------------------------------------------------------------------

    def _build_stream(self) -> tuple[MarketStream | None, CapitalStreamClient | None]:
        """Canli kotasyon akisini kurar — YALNIZCA gercek broker varsa.

        Mock broker ve backtest'te akis YOKTUR ve olmamalidir: orada
        fiyat zaten deterministik olarak beslenir, bir soket acmak
        testleri aga bagimli hale getirirdi.

        Akisin bagli olup olmamasi bayat veri kapisinin ANLAMINI
        degistirir; ikisi birlikte okunmali (bkz. `_quote_age`).
        """
        if not hasattr(self.broker, "stream_session"):
            return None, None

        stream = MarketStream(
            max_staleness_seconds=self.config.data.max_staleness_seconds,
        )
        client = CapitalStreamClient(stream, session_provider=self.broker.stream_session)
        return stream, client

    def _build_broker(self) -> Broker:
        """Config'ten broker kurar. ORTAM KAPISI burada da uygulanir."""
        name = self.config.capital.broker
        if name is BrokerName.MOCK:
            return MockBroker(equity=self.config.capital.initial_equity_usd)
        if name is BrokerName.CAPITAL_COM:
            import os

            from src.execution.capital_com import CapitalComBroker

            return CapitalComBroker(
                environment=self.config.environment,
                api_key=os.environ.get("CAPITAL_API_KEY", ""),
                identifier=os.environ.get("CAPITAL_IDENTIFIER", ""),
                password=os.environ.get("CAPITAL_PASSWORD", ""),
            )
        if name is BrokerName.ALPACA:
            from src.execution.alpaca_broker import AlpacaBroker

            # Gercek hisse: gecelik finansman yok, spread borsa spread'i.
            # earnings_drift maliyet kapisini yalnizca burada geciyor
            # (3.66x vs CFD'de 1.75x) — bkz. src/cost/venues.py
            return AlpacaBroker(environment=self.config.environment)
        raise ValueError(f"desteklenmeyen broker: {name}")

    def reports(self) -> dict[str, str]:
        """Disaridan okunabilir rapor uretecleri.

        Eskiden bunlar Telegram komutlariydi (`/status`, `/pnl`, ...).
        Telegram kaldirildi ama raporlarin kendisi kaldi: artik CLI
        (`scripts/status.py`) ve dashboard ayni ureteclerden okuyor.

        Komutlarin aksine bunlar YALNIZCA OKUR. Durdurma/duraklatma
        gibi eylemler `scripts/control.py` uzerinden, acikca
        cagrilarak yapilir — bir sohbet penceresinden kazara
        tetiklenemezler.
        """
        return {
            "durum": self.status().render(),
            "pozisyonlar": format_positions(self._position_dicts()),
            "pnl": self._pnl_report(),
            "maliyet": self._costs_report(),
            "kalibrasyon": self._calibration_report(),
        }

    # ------------------------------------------------------------------
    # Ana dongu
    # ------------------------------------------------------------------

    def run(self, max_iterations: int | None = None, tick_seconds: float = 5.0) -> None:
        # Para birimini ILK ISTE ogren: baslangic raporu dogru birimle
        # ciksin ve ilk sinyalde kur zaten bilinsin.
        self._refresh_account_currency()
        """Ana dongu. Piyasa kapaliyken de doner (gece isleri)."""
        self._running = True
        self._install_signal_handlers()
        self.broker.connect()
        # Akis brokerden SONRA baslar: WS oturumu CST/token ister ve
        # onlar ancak broker baglandiktan sonra vardir.
        if self.stream_client is not None:
            self.stream_client.start()

        # POZISYONLARI GERI AL — ilk mutabakattan ONCE.
        #
        # Sira kritik: mutabakat once kosarsa brokerdeki pozisyonlari
        # "ghost" sayar, kritik alarm uretir ve sistemi duraklatir.
        # Kurtarma once kostugunda mutabakat zaten eslesen bir tablo
        # gorur ve sessizce temiz doner.
        self._recover_positions()
        self.notifier.send(
            f"Ruki basladi — ortam {self.config.environment.value}, "
            # Para birimi SABIT YAZILMAZ: hesap CHF olabilir ve "$"
            # yazmak raporu yanlis okutur. Bilinmiyorsa birim
            # yazilmaz — yanlis birim, birimsiz sayidan kotudur.
            f"broker {self.broker.name}, ozkaynak {self.state.equity:.2f} "
            f"{self.fx.account_currency if getattr(self, '_currency_known', False) else ''}".rstrip()
        )

        iteration = 0
        try:
            while self._running:
                iteration += 1
                self._run_one_tick()
                if max_iterations is not None and iteration >= max_iterations:
                    break
                time.sleep(tick_seconds)
        except KeyboardInterrupt:
            log.info("kesinti alindi, kapatiliyor")
        finally:
            self.shutdown()

    def _run_one_tick(self) -> None:
        """Bir dongu adimi — GECICI hatalara dayanikli.

        ONCEKI TASARIM VE NEDEN YANLISTI:
          `run()` icindeki tek bir `except Exception` bloğu, HERHANGI
          bir tick hatasinda kill switch'i tetikleyip surecin
          kapanmasina yol aciyordu.

          Gerceklesen olay (2026-09-06 22:59): oturum yenilenirken
          `RemoteDisconnected` alindi — rutin bir ag hiccup'i. Sistem
          kill switch'e gitti, duzgun kapandi (cikis kodu 0) ve
          launchd "basarili cikis" sayip yeniden BASLATMADI. Sistem
          Salı gunu boyunca — ilk gercek islem gunu — olu kaldi.

        YENI AYRIM:
          GECICI (ag, zaman asimi, 5xx): sayilir, sonraki tick'te
            tekrar denenir. Ust uste MAX_CONSECUTIVE_ERRORS kez
            olursa kill switch'e gider — sürekli basarisizlik artik
            "gecici" degildir.
          OLUMCUL (mantik hatasi, bozuk veri): dogrudan kill switch.

        Kill switch tetiklense bile SUREC YASAMAYA DEVAM EDER:
          `_tick` islem yapmayi durdurur ama mutabakat ve nabiz
          surer, `ruki status` calisir ve operator durumu gorebilir.
          Olu bir surec, durdurulmus bir surecten daha kotudur —
          cunku hicbir sey raporlamaz.
        """
        try:
            self._tick()
        except TRANSIENT_ERRORS as exc:
            self._consecutive_errors += 1
            self.state.last_error = f"{type(exc).__name__}: {exc}"
            REGISTRY.increment("transient_errors")

            if self._consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                log.error(
                    "ust uste %d gecici hata — kill switch",
                    self._consecutive_errors,
                )
                self.notifier.critical(
                    f"Ust uste {self._consecutive_errors} gecici hata: {exc}",
                    source="dongu",
                )
                self.kill.on_exception(exc)
            else:
                log.warning(
                    "gecici hata (%d/%d), devam ediliyor: %s",
                    self._consecutive_errors, MAX_CONSECUTIVE_ERRORS, exc,
                )
            return
        except Exception as exc:  # noqa: BLE001
            # Bolum 11.7: OLUMCUL yakalanmamis exception kill switch.
            log.exception("ana dongude olumcul hata")
            self.state.last_error = str(exc)
            self.notifier.critical(
                f"Olumcul hata: {type(exc).__name__}: {exc}", source="dongu"
            )
            self.kill.on_exception(exc)
            return

        if self._consecutive_errors:
            log.info("baglanti toparlandi (%d hatadan sonra)", self._consecutive_errors)
            self._consecutive_errors = 0

    def _tick(self) -> None:
        """Tek bir dongu adimi."""
        self.watchdog.beat()
        REGISTRY.beat("main_loop", self.config.monitoring.watchdog_timeout_seconds)
        self._write_heartbeat()

        now = now_utc()

        # 0) Kazanc takvimi gunluk tazelenir — sirketler tarih degistirir.
        self._load_event_calendar()

        # 1) Mutabakat (60 sn) — islemden ONCE gelir.
        # Yerel durumun yanlis oldugu bir dunyada sinyal uretmek anlamsizdir.
        if self._due(self.state.last_reconcile_at, self.config.execution.reconcile_interval_seconds, now):
            self._reconcile()

        # 2) Hesap sagligi — drawdown limiti kill switch tetikleyebilir.
        portfolio = self._portfolio_state(now)
        breaches = self.risk.check_account_health(portfolio)
        if breaches:
            for b in breaches:
                log.warning("hesap limiti: %s", b)
            REGISTRY.increment("account_breaches", len(breaches))

        # 3) Kill switch devredeyse yalnizca izleme yapilir.
        if self.kill.is_engaged:
            return

        # 4) Genis tarama.
        #
        # SABIT ARALIK TEK BASINA YETMEZ: 5 dakikalik dongu, seans
        # acilisina gore rastgele bir faza oturur. Olculdu — acilis
        # karartmasi 13:35'te bitiyorsa ilk tarama 13:35 ile 13:39
        # arasinda herhangi bir dakikada olabilir, yani 4 dakikaya
        # kadar gecikme. Gunun en likit ve en hareketli dakikalari
        # tam orada.
        #
        # Bu yuzden ISLEM YAPILABILIR duruma GECISTE tarama zorlanir.
        tradeable_now = self.calendar.is_open(now) and not self._in_session_blackout(now)
        just_opened = tradeable_now and not self._was_tradeable
        self._was_tradeable = tradeable_now

        if just_opened:
            log.info("islem penceresi acildi — tarama zorlaniyor")
            self._scan(now)
        elif self._due(self.state.last_scan_at, self.config.data.scan_interval_seconds, now):
            self._scan(now)

        # 5) Islem yalnizca borsa acikken.
        if not self.calendar.is_open(now):
            return

        # 5a) TAKIP STOPU BAKIMI — yeni pozisyondan ONCE.
        #
        # Capital.com hisse CFD'lerinde broker tarafli takip stopu YOK
        # (trailingStopsPreference: NOT_AVAILABLE). Bolum 9.2 ise ATR
        # takip stopu sart kosuyor ve olculen edge ona bagli: sabit
        # hedefe cevrildiginde profit factor 0.48'den 0.23'e dusuyordu.
        #
        # Yani takip BIZDE calismak zorunda. Bu cagri olmadan sistem
        # backtest'te takip stopuyla, canlida SABIT stopla islem
        # yapardi — ayni kodun her yerde ayni davranmasi sozlesmesinin
        # (Bolum 9.3) sessiz ihlali.
        self._maintain_trailing_stops(now)

        # 5b) SURE BAZLI CIKIS — yeni pozisyondan ONCE.
        #
        # Backtest motoru bunu YAPIYOR (engine.py `_close(..., "time")`),
        # canli dongu YAPMIYORDU. Sonucu somut: earnings_drift tezi
        # "aciklamadan sonraki 5 gun" demesine ragmen, canlida pozisyon
        # 5. gunde kapanmiyordu — yalnizca stop veya hedef vurulursa
        # kapaniyordu. Stop 3xATR oldugu icin (DELL'de girisin %19
        # asagisi) pozisyon pratikte SURESIZ tutuluyordu.
        #
        # Bu, ayni kodun her yerde ayni davranmasi sozlesmesinin
        # (Bolum 9.3) ihlaliydi: backtest 5 gunde cikan bir stratejiyi
        # olcuyor, canli sistem hic cikmayan bir stratejiyi calistiriyordu.
        # Iki farkli strateji, tek bir isim.
        self._close_expired_positions(now)

        self._evaluate_candidates(now)

    @staticmethod
    def _signal_day(now: datetime) -> date:
        """Gunluk sinyal kapisinin gunu: ET islem gunu (UTC takvim gunu DEGIL).

        UTC kullanmak sayaci 19:00/20:00 ET'de (UTC gece yarisi) sifirlardi.
        """
        return to_market(now).date()

    def _due(self, last: datetime | None, interval_seconds: float, now: datetime) -> bool:
        return last is None or (now - last).total_seconds() >= interval_seconds

    def _in_session_blackout(self, now: datetime) -> bool:
        """Seans acilis/kapanis karartmasinda miyiz?

        Yalnizca SEANS karartmasina bakar (kazanc, makro gibi sembol
        bazli sebeplere degil): amac "islem penceresi acildi mi"
        sorusunu cevaplamak, tek bir sembol icin karar vermek degil.
        """
        session = self.calendar.session_for(now)
        if session is None:
            return True
        return (
            session.minutes_from_open(now) < self.config.blackouts.session_open_minutes
            or session.minutes_to_close(now) <= self.config.blackouts.session_close_minutes
        )

    # ------------------------------------------------------------------
    # Tarama ve degerlendirme
    # ------------------------------------------------------------------

    def _scan(self, now: datetime) -> None:
        """KATMAN 1 — genis tarama (Bolum 7.1).

        Skorlama ve secim mantigi `data/scanner.py` icindedir; burada
        yalnizca baglam toplanir. Ayirmanin sebebi: tarama sistemin
        GORDUGU her seyi belirler ve orkestratöre gomulu haliyle
        bagimsiz test edilemiyordu.
        """
        self.state.last_scan_at = now
        REGISTRY.increment("scans")

        contexts: dict[str, MarketContext] = {}
        for ticker in self.universe.tickers[: self.config.universe.max_symbols_scanned]:
            ctx = self._build_context(ticker, now)
            if ctx is not None:
                contexts[ticker] = ctx

        # STRATEJI ILGISI: hangi semboller ACIK BIR STRATEJIYI
        # ateslıyor. Bunlar skor siralamasina BAKILMAKSIZIN aday
        # listesinde kalir.
        #
        # Olculen kor nokta (2026-09-11): earnings_drift'in en guclu
        # adayi ROST (SUE +4.89) skor siralamasinda 158/190'daydi ve
        # ilk 40'a giremedigi icin HIC DEGERLENDIRILMEDI. Skor
        # fonksiyonu hacim/ADX/volatiliteye bakar; bunlarin hicbiri
        # acik olan stratejinin baktigi seyle ilgili degildir.
        #
        # Stratejiler SAF fonksiyondur (Bolum 9.3), yani burada
        # cagirmak yan etkisizdir ve ucuzdur: yalnizca bir DataFrame
        # satiri okurlar.
        # ISLEM GOREMEYEN SEMBOLLERI CIKAR.
        #
        # `require_tradable_epic: true` config'te yaziyordu, tarayicida
        # filtre VARDI, `InstrumentMap` bilgiyi TUTUYORDU — ama
        # orkestrator `tradable` argumanini hic gecirmiyordu. Filtre
        # olu koddu.
        #
        # Olculdu (2026-09-14): gunun TEK strateji sinyali O (Realty
        # Income) uzerindeydi; O Capital.com'da islem gormuyor. Sinyal
        # uretildi, sabitlendi, sonra "kotasyon inf sn eski" diye
        # elendi. Gunun tek firsati islem goremeyen bir sembole gitti.
        #
        # YALNIZCA OGRENILMIS OLUMSUZLUK elenir; bilinmeyen sembol
        # gecer. Tersi, soguk onbellekte her seyi eler ve sistemi
        # tamamen durdururdu.
        elenecek = self.instruments.known_untradable
        if elenecek:
            atilan = [t for t in contexts if t in elenecek]
            if atilan:
                log.info(
                    "islem goremeyen %d sembol adaylardan cikarildi (%s)",
                    len(atilan), ", ".join(sorted(atilan)[:6]),
                )
            contexts = {t: c for t, c in contexts.items() if t not in elenecek}

        interest = self._strategy_interest(contexts)
        if interest:
            log.info(
                "strateji ilgisi: %d sembol sabitlendi (%s)",
                len(interest), ", ".join(sorted(interest)[:8]),
            )

        candidates = self.scanner.scan(
            contexts,
            open_positions=set(self.paper.state.positions),
            strategy_interest=interest,
        )
        self.state.candidates = [
            Candidate(c.ticker, c.score, c.sector, c.context) for c in candidates
        ]

        REGISTRY.gauge("candidates", len(candidates))
        log.info("%s", self.scanner.summary(candidates, len(self.universe.tickers)))

        self._sync_stream_watchlist()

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

    def _sync_stream_watchlist(self) -> None:
        """Tarama sonucunu canli akisin abonelik listesine cevirir.

        KATMAN 1 -> KATMAN 2 gecisi tam olarak burasidir: genis tarama
        195 sembolu ucretsiz gunluk veriyle eler, en iyi adaylar 40
        enstrumanlik sert WS limitine girer (Bolum 7.1).

        Acik pozisyonlu semboller SABITLENIR: bir pozisyonun fiyatini
        gormeyi birakmak, takip stopunu kor birakmak demektir.
        """
        if self.stream_client is None:
            return

        epics: list[str] = []
        for candidate in self.state.candidates:
            epic = self.instruments.epic_for(candidate.ticker)
            if epic:
                epics.append(epic)

        pinned = {
            epic
            for ticker in self.paper.state.positions
            if (epic := self.instruments.epic_for(ticker))
        }
        self.stream_client.set_watchlist(epics, pinned)


    def _evaluate_candidates(self, now: datetime) -> None:
        """KATMAN 2 — dar takip: sinyal -> maliyet -> risk -> emir."""
        portfolio = self._portfolio_state(now)
        calibration = evaluate_calibration(
            self.state.calibration_predictions,
            self.state.calibration_outcomes,
            self.config.leverage.calibration_min_trades,
        )

        for candidate in self.state.candidates:
            if candidate.ticker in self.paper.state.positions:
                continue
            if self._has_inflight_order(candidate.ticker, now):
                continue
            # Kilit, gec dolan emri AZ ONCE sahiplenmis olabilir: pozisyon
            # artik yerelde. Zincire devam etmek ikinci giris denemesi olur.
            if candidate.ticker in self.paper.state.positions:
                continue
            ctx = candidate.context
            if ctx is None:
                continue

            # --- STRATEJI ---
            signals = [s for strat in self.strategies if (s := self._safe_eval(strat, ctx)) is not None]
            if not signals:
                continue
            REGISTRY.increment("raw_signals", len(signals))

            # --- SINYAL BIRLESTIRME ---
            merged = self.aggregator.aggregate(ctx, signals, self.config.data.max_spread_multiple)
            if isinstance(merged, Abstention):
                REGISTRY.increment("abstentions")
                continue
            signal = merged.signal

            regime_state = detect_regime(
                ctx.feature("adx"), ctx.feature("atr_percentile"),
                ema_aligned(ctx.feature("ema_9"), ctx.feature("ema_21"), ctx.feature("ema_50")),
            )

            # --- MALIYET FILTRESI (risk motorundan ONCE, Bolum 4) ---
            # KUR — hesap CHF, enstruman USD olabilir. Kur bilinmiyorsa
            # ISLEM YAPILMAZ: 1.0 varsayip devam etmek, kur farki kadar
            # (CHF/USD'de ~%25) yanlis boyutla islem yapmaktir ve hata
            # sessizdir, cunku sonuc makul gorunur.
            info = self.instruments.get(signal.ticker)
            instrument_currency = getattr(info, "currency", None) or "USD"
            fx_rate = self.fx.rate(instrument_currency)
            if fx_rate is None:
                REGISTRY.increment("rejected_fx_unknown")
                log.warning(
                    "%s: %s kuru bilinmiyor — islem atlandi",
                    signal.ticker, instrument_currency,
                )
                continue

            # ON BOYUT — maliyet kapisi bunun uzerinden hesaplanir.
            #
            # Kaldirac tavani BURADA DA uygulanmali: maliyet kapisi
            # kirpilmamis (buyuk) bir boyutla degerlendirilirse,
            # gercekte acilacak kucuk pozisyon icin YANLIS bir
            # edge/maliyet orani uretir — spread nominale oransal
            # oldugu icin kapi oldugundan kolay gorunur.
            # GUNLUK SINYAL KAPISI — risk motorundan ONCE.
            #
            # Motorun kendi limitleri POZISYON bazlidir; bu kapi GUN
            # bazlidir ve "her biri makul, toplami felaket" durumunu
            # engeller.
            bugun = self._signal_day(now)
            if self._signals_day != bugun:
                self._signals_day, self._signals_today = bugun, 0
            if self._signals_today >= self.config.signals.max_signals_per_day:
                log.info(
                    "gunluk sinyal siniri doldu (%d) — %s atlandi",
                    self.config.signals.max_signals_per_day, signal.ticker,
                )
                continue

            provisional = calculate_size(
                signal, portfolio.equity, self.config.risk,
                margin_rate=self.instruments.margin_rate_for(signal.ticker, self.config.risk.default_margin_rate),
                regime_multiplier=regime_state.size_multiplier,
                fx_rate=fx_rate,
                max_leverage=self.risk.leverage.ladder.current_cap,
                existing_notional_account=portfolio.gross_notional,
                max_position_leverage=(
                    self.risk.leverage.ladder.current_cap / self.config.risk.max_concurrent_positions
                    if self.config.risk.max_concurrent_positions > 0 else None
                ),
                max_margin_used_pct=self.config.risk.max_margin_used_pct,
                existing_margin_account=portfolio.margin_used,
            )
            if not provisional.is_viable:
                continue
            cost_decision = self.cost_filter.evaluate(
                signal, provisional.size, atr=ctx.feature("atr_14"),
                # FINANSMAN GERCEK TUTMA SURESINDEN hesaplanmali.
                # Varsayilan 3 gundu; sinyal 5 gun tutulacaksa maliyet
                # eksik cikar ve kapi OLDUGUNDAN KOLAY gorunur.
                # Backtest bunu zaten sinyalden aliyordu (engine.py:339);
                # canli yol almiyordu — ayni kod her yerde ayni
                # davranmali (Bolum 9.3).
                expected_holding_days=signal.max_holding_days or 3.0,
            )
            if not cost_decision.passed:
                REGISTRY.increment("rejected_cost")
                log.info("%s maliyet filtresinde elendi: %s", signal.ticker, cost_decision)
                continue

            # --- RISK MOTORU (MUTLAK VETO) ---
            min_size, size_step = self.instruments.lot_constraints(signal.ticker)
            decision = self.risk.evaluate(
                signal=signal,
                state=portfolio,
                calibration=calibration,
                sector=candidate.sector,
                margin_rate=self.instruments.margin_rate_for(signal.ticker, self.config.risk.default_margin_rate),
                min_deal_size=min_size,
                deal_size_step=size_step,
                regime_multiplier=regime_state.size_multiplier,
                realized_vol_annual=ctx.feature("realized_vol_20"),
                data_age_seconds=self._quote_age(signal.ticker, now),
                # BESLEME NABZI ayri gecer: "bu sembol hareket etmedi"
                # ile "hicbir sembolden mesaj gelmiyor" farkli sorular.
                feed_silence_seconds=self._feed_age_seconds(),
                at=now,
                # Nihai boyut BURADAN cikar; kur gecmezse %23.6 hata.
                fx_rate=fx_rate,
            )
            if not decision.approved:
                REGISTRY.increment("rejected_risk")
                log.info("%s risk motorunda elendi: %s", signal.ticker, decision)
                continue

            self._open_position(signal, decision, ctx, portfolio, cost_decision, candidate.sector)
            portfolio = self._portfolio_state(now)

    def _open_position(self, signal, decision, ctx, portfolio, cost_decision, sector) -> None:  # noqa: ANN001
        """Onaylanmis sinyali pozisyona cevirir.

        SIRA KRITIK: ex-ante gerekce POZISYON ACILMADAN ONCE muhurlenir
        (Bolum 17.1). Emir once gonderilip gerekce sonra yazilirsa,
        gerekce artik sonucu bilen bir gerekcedir.
        """
        # MEKAN SAATI KAPISI — borsa takviminden AYRI.
        #
        # Borsa takvimi ABD seansini bilir; emri gonderdigimiz yer CFD
        # saglayicisidir ve saatleri farklidir. Capital.com'un AAPL
        # CFD'si PAZARTESI 21:00'a kadar kapali — yani ABD seansinin
        # tamami mekan disinda. Bu kapi olmadan her Pazartesi tum
        # emirler reddedilir ve sistem bozuk gorunur.
        info = self.instruments.get(signal.ticker)
        hours = getattr(info, "opening_hours", None) if info else None
        if hours is not None and not hours.is_open(now_utc()):
            REGISTRY.increment("rejected_venue_closed")
            log.info(
                "%s: mekan kapali (%s) — emir gonderilmedi",
                signal.ticker, hours.describe(),
            )
            return

        epic = self.instruments.epic_for(signal.ticker) or signal.ticker

        sealed = seal_rationale(
            signal, decision,
            expected_value_usd=cost_decision.expected_value_usd,
            estimated_cost_usd=cost_decision.cost_usd,
        )
        snapshot = capture_snapshot(ctx, signal, decision, portfolio, sector=sector)

        outcome = self.paper.open_position(
            signal=signal,
            decision=decision,
            epic=epic,
            sector=sector,
            estimated_cost=cost_decision.cost_usd,
            spread_cost=cost_decision.cost.spread_usd,
            atr=ctx.feature("atr_14"),
        )
        if not outcome.is_filled:
            # UCUSTAKI EMIR ISARETLENIR — yoksa AYNI SINYAL ICIN
            # DEFALARCA EMIR GIDER.
            #
            # Gerceklesen olay (2026-09-09 18:46): DELL emri "pending"
            # dondu, yani brokere ULASTI ama henuz dolmadi. Pozisyon
            # yerel duruma ancak DOLUNCA yazildigi icin bir sonraki
            # tick (5 sn) ayni adayi butun kapilardan tekrar gecirdi ve
            # YENI bir emir gonderdi. Bes tick, bes emir; ikisi doldu.
            # Yerel durum 1 pozisyon, brokerde 2 pozisyon.
            #
            # Bu, mutabakat uyusmazligina ve %30 risk ayariyla
            # HEDEFLENENIN IKI KATI pozisyona yol acar. Emir gonderilmis
            # olmasi tek basina yeterli sebeptir: dolup dolmadigini
            # bilmiyorsak, YENISINI GONDERMEK en kotu secenektir.
            if outcome.submitted:
                self._inflight_orders[signal.ticker] = InflightOrder(
                    at=now_utc(),
                    signal=signal,
                    decision=decision,
                    sector=sector,
                    estimated_cost=cost_decision.cost_usd,
                    spread_cost=cost_decision.cost.spread_usd,
                )
                log.info(
                    "%s emri ucusta (dolmadi: %s) — dolana kadar yeni emir gonderilmeyecek",
                    signal.ticker, outcome,
                )
            else:
                log.info("%s emri dolmadi: %s", signal.ticker, outcome)
            return

        self._inflight_orders.pop(signal.ticker, None)
        # Bildirimde DEFTERE YAZILAN giris fiyati kullanilir: onay seviyesi
        # olmayan dolumda `filled_price` None'dir ve `:.2f` tick'i dusururdu.
        booked = self.paper.state.positions.get(signal.ticker)
        entry_px = booked.entry_price if booked is not None else (
            outcome.result.filled_price or signal.entry_price
        )
        self._signals_today += 1
        REGISTRY.increment("positions_opened")
        self.state.trades_this_week += 1
        self.notifier.send(
            f"GIRIS {signal.ticker} {signal.direction.value} {outcome.result.filled_size:.4f} @ "
            f"{entry_px:.2f}\n"
            f"stop {signal.stop_price:.2f} | hedef {signal.target_price:.2f} | "
            f"guven {signal.confidence:.2f}\n"
            f"NEDEN: {sealed.neden_calismali[:200]}\n"
            f"NEDEN YANILIRIM: {sealed.neden_yanilmis_olurum[:200]}"
        )
        log.info("pozisyon acildi: %s (%d ozellik dondu)", signal.ticker, snapshot.feature_count)

    def _recover_positions(self) -> None:
        """Yeniden baslatmada acik pozisyonlari SAHIPLENIR.

        Bu metod olmadan her yeniden baslatma bir insan mudahalesi
        gerektiriyordu ve zinciri sabitti:

            surec yeniden baslar -> pozisyonlarini unutur
            -> mutabakat brokerdeki pozisyonu "ghost" gorur
            -> kritik alarm -> sistem kendini duraklatir
            -> ELLE flatten + resume

        2026-09-09'da uc kez yasandi. Otonom bir sistemde en pahali
        ariza budur: sistem bozuk degildir, yalnizca DURUR.

        IKI KAYNAK BIRLESTIRILIR:
          broker -> HANGI pozisyon acik (tek dogru kaynak)
          depo   -> NEDEN acildi (gerekce, sure penceresi, takip stopu)

        Kayit bulunamazsa pozisyon YINE sahiplenilir; yalnizca gerekcesi
        eksik kalir ve gurultulu uyarilir. Sahiplenmemek, brokerde
        sahipsiz ve yonetilmeyen bir pozisyon birakmak olurdu — stop'u
        brokerde durur ama takip stopu ve sure bazli cikis calismaz.
        """
        if self.position_store is None:
            return

        try:
            broker_positions = self.broker.get_positions()
        except Exception as exc:  # noqa: BLE001
            log.warning("acilista broker pozisyonlari okunamadi: %s", exc)
            return

        if not broker_positions:
            return

        stored = self.position_store.load_open()
        recovered, orphaned = 0, 0

        for bpos in broker_positions:
            ticker = bpos.ticker or bpos.epic
            if ticker in self.paper.state.positions:
                continue

            record = stored.get(bpos.broker_deal_id) or stored.get(f"ticker:{ticker}")
            signal = snapshot_to_signal(record["snapshot"]) if record else None

            if signal is None:
                # SAHIPLEN, ATLAMA.
                #
                # Atlamak daha "temiz" gorunur ama sonucu tam olarak
                # kacinmaya calistigimiz durumdur: pozisyon brokerde
                # sahipsiz kalir, mutabakat onu her turda ghost gorur,
                # sistem duraklar ve insan bekler.
                #
                # Gerekce UYDURULMAZ, EKSIK OLDUGU YAZILIR: boylece
                # islem defteri "bu pozisyonun ex-ante gerekcesi
                # kayboldu" der — sonucu bilen sahte bir gerekce degil.
                signal = self._recovery_signal(bpos, ticker)
                orphaned += 1
                log.warning(
                    "%s brokerde acik ama yerel kaydi YOK — gerekcesiz sahipleniliyor "
                    "(deal %s). Sure bazli cikis ve takip stopu bu pozisyonda calismaz; "
                    "brokerdeki stop/hedef gecerli.",
                    ticker, bpos.broker_deal_id,
                )
            else:
                recovered += 1

            # GERCEK acilis saati depodan gelir, "simdi"den degil:
            # aksi halde her yeniden baslatma tutma saatini sifirlar ve
            # sure bazli cikis hicbir zaman tetiklenmez.
            self.paper.adopt_position(
                signal=signal,
                broker_position=bpos,
                sector=self.sectors.get(ticker),
                entry_ts=record.get("opened_at") if record else None,
            )

        if recovered or orphaned:
            log.info(
                "acilista pozisyon kurtarma: %d sahiplenildi, %d kayitsiz",
                recovered, orphaned,
            )
            self.notifier.send(
                f"Yeniden baslatma: {recovered} pozisyon sahiplenildi"
                + (f", {orphaned} kayitsiz" if orphaned else "")
            )
        if orphaned:
            self.notifier.critical(
                f"{orphaned} pozisyon brokerde acik ama yerel kaydi yok — "
                "gerekce ve cikis kurallari eksik, ELLE kontrol et"
            )

    def _recovery_signal(self, bpos, ticker: str) -> Signal:  # noqa: ANN001
        """Kaydi kaybolmus pozisyon icin ASGARI sinyal.

        GEREKCE UYDURULMAZ. Buraya yazilan metin "gerekce kayboldu"
        der; sonucu bilen sahte bir gerekce yazmak, ex-ante gerekce
        sozlesmesini (Bolum 17.1) delerdi ve islem defteri denetlenemez
        hale gelirdi.

        `max_holding_days` ve `trail_atr` BOS birakilir — bilmedigimiz
        bir sure penceresi uydurmak, pozisyonu yanlis gunde kapatmak
        demektir. Bu pozisyon brokerdeki stop/hedef ile korunur ve
        operator uyarilir.
        """
        return Signal(
            ticker=ticker,
            direction=bpos.direction,
            entry_price=bpos.entry_price,
            stop_price=bpos.stop_price or bpos.entry_price * 0.9,
            target_price=bpos.take_profit or bpos.entry_price * 1.1,
            confidence=0.0,
            strategy="recovered",
            strategy_version="0",
            rationale=Rationale(
                neden_calismali=(
                    "GEREKCE KAYIP: bu pozisyon brokerde acik bulundu ama yerel "
                    "kaydi yok. Acilis gerekcesi kurtarilamadi; uydurulmadi."
                ),
                neden_yanilmis_olurum=(
                    "Pozisyonun neden acildigi bilinmiyor, dolayisiyla tezinin hala "
                    "gecerli olup olmadigi da bilinmiyor. Yalnizca brokerdeki "
                    "stop/hedef korumasi gecerlidir."
                ),
            ),
            ts=now_utc(),
            regime=Regime.RANGE,
            features={},
        )

    def _has_inflight_order(self, ticker: str, now: datetime) -> bool:
        """Bu sembol icin brokerde bekleyen bir emrimiz var mi?

        Emir gonderildi ama dolmadiysa sembol KILITLENIR. Kilidi acmanin
        iki yolu var ve ikisi de "tahmin etmek" degil:

          1. Emir dolar    -> `_open_position` kilidi kaldirir.
          2. Zaman asimi   -> BROKERE SORULUR. Emir hala bekliyorsa
             kilit surer; ortada emir de pozisyon da yoksa emir olmus
             demektir ve kilit kalkar.

        Zaman asiminda kilidi SORMADAN acmak, dolmasi geciken bir emrin
        uzerine ikincisini gondermek olurdu — yani duzeltilen hatanin
        yavas cekimde tekrari.
        """
        inflight = self._inflight_orders.get(ticker)
        if inflight is None:
            return False

        if (now - inflight.at).total_seconds() < INFLIGHT_ORDER_TIMEOUT_SECONDS:
            return True

        try:
            epic = self.instruments.epic_for(ticker) or ticker
            still_working = any(o.epic == epic for o in self.broker.get_working_orders())
            filled = next((p for p in self.broker.get_positions() if p.epic == epic), None)
        except Exception as exc:  # noqa: BLE001
            # Brokere ulasilamiyorsa KILIT SURER. Bilmemek, ikinci bir
            # emir gondermek icin gerekce degildir.
            log.warning("%s ucustaki emir durumu sorulamadi: %s — kilit suruyor", ticker, exc)
            self._inflight_orders[ticker] = replace(inflight, at=now)
            return True

        if filled is not None:
            # EMIR DOLMUS — pozisyonu SAHIPLEN ve kilidi kaldir.
            #
            # Yalnizca kilidi surdurmek yetmez: pozisyon yerelde yoksa
            # yonetilmez (takip stopu calismaz) ve mutabakat her turda
            # "ghost_position" diye kritik alarm uretir. Kilit
            # "ikinci emir gitmesin" sorununu cozer, SAHIPLENME ise
            # "pozisyon sahipsiz kalmasin" sorununu.
            self.paper.adopt_position(
                signal=inflight.signal,
                broker_position=filled,
                decision=inflight.decision,
                sector=inflight.sector,
                estimated_cost=inflight.estimated_cost,
                spread_cost=inflight.spread_cost,
            )
            self._inflight_orders.pop(ticker, None)
            REGISTRY.increment("positions_adopted")
            # Gec dolan emir de BUGUNUN bir sinyalidir: sayilmazsa gunluk
            # sinyal siniri gec dolumlarla sessizce delinir. (Yeniden
            # baslatmada kurtarilan pozisyonlar `_recover_positions`
            # yolundan gelir ve SAYILMAZ.)
            bugun = self._signal_day(now)
            if self._signals_day != bugun:
                self._signals_day, self._signals_today = bugun, 0
            self._signals_today += 1
            self.notifier.send(
                f"GIRIS (gec dolum) {ticker} {inflight.signal.direction.value} "
                f"{filled.size:.4f} @ {filled.entry_price:.2f}\n"
                f"stop {filled.stop_price or inflight.signal.stop_price:.2f} | "
                f"hedef {filled.take_profit or inflight.signal.target_price:.2f}"
            )
            return False

        if still_working:
            self._inflight_orders[ticker] = replace(inflight, at=now)
            log.info("%s emri hala brokerde bekliyor", ticker)
            return True

        log.warning(
            "%s emri %.0f sn sonra brokerde bulunamadi — dusmus sayiliyor, kilit kalkti",
            ticker, INFLIGHT_ORDER_TIMEOUT_SECONDS,
        )
        self._inflight_orders.pop(ticker, None)
        return False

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

    def _build_context(self, ticker: str, now: datetime) -> MarketContext | None:
        """DB'den son mumlari okuyup karar cercevesi uretir."""
        from src.db.session import session_scope

        try:
            with session_scope() as session:
                frame = load_candles(session, ticker, "1d")
        except Exception as exc:  # noqa: BLE001
            log.debug("%s icin veri okunamadi: %s", ticker, exc)
            return None

        if frame is None or len(frame) < 220:
            return None

        decision = decision_frame(frame)
        row = decision.iloc[-1]
        if pd.isna(row.get("atr_14")) or pd.isna(row.get("prev_close")):
            return None

        self.feed.beat(now)
        regime_state = detect_regime(
            adx=_f(row.get("adx")),
            atr_percentile=_f(row.get("atr_percentile")),
            ema_stack_aligned=ema_aligned(_f(row.get("ema_9")), _f(row.get("ema_21")), _f(row.get("ema_50"))),
            bb_width=_f(row.get("bb_width")),
        )
        return MarketContext(
            ticker=ticker,
            ts=now,
            decision=row,
            regime=regime_state.regime,
            sector=self.sectors.get(ticker),
            reference_price=self._reference_price(ticker, frame, now),
            history=frame,
            extras=self._context_extras(ticker, now),
        )

    def _reference_price(self, ticker: str, frame, now: datetime) -> float:  # noqa: ANN001
        """Sinyalin fiyatlanacagi referans — CANLI kotasyon varsa O.

        ONCEDEN HEP DUNKU KAPANIS kullaniliyordu ve bu, canli akis
        baglandiktan sonra somut olarak emir gondermeyi engelledi:

            sinyal fiyati 533.88 (dunku kapanis)
            broker fiyati 544.83 (canli)
            sapma %2.05 > %2.0 limiti  ->  EMIR GONDERILMEDI

        `OrderManager` sinyal fiyati ile broker fiyatini karsilastirip
        arayi buyukse emri iptal ediyor — ki bu DOGRU bir korumadir:
        bayat fiyatla hesaplanmis bir emir, hesaplandigi dunyada
        yasamiyor demektir. Ama koruma, girisi bilerek bayat besleyen
        bir sistemde her gun tetiklenir ve gercek amacini (ani fiyat
        sicramasini yakalamak) kaybeder.

        Giris fiyati canliya baglaninca stop ve hedef de dogru
        seviyelerde hesaplanir: stop = giris - 3xATR olduguna gore
        bayat girisle hesaplanan stop da bayattir.

        Kotasyon yoksa veya BAYATSA kapanisa donulur — bayat kotasyon
        bayat kapanistan daha iyi degildir ve tazelik kapisi zaten
        sinyali risk motorunda durdurur.
        """
        close = float(frame["close"].iloc[-1])
        if self.stream is None:
            return close

        # ONBELLEKTEN OKU, COZME: `epic_for` bilinmeyen sembolde brokere
        # gider ve burasi her taramada 195 sembol icin cagriliyor.
        # Zaten yalnizca ABONE olunan ~40 epic'in kotasyonu var; geri
        # kalani icin broker sorgusu yapmak, sonucu kesin None olan bir
        # istegi 155 kez gondermek olurdu.
        info = self.instruments.get(ticker)
        if info is None:
            return close

        quote = self.stream.cache.get_fresh(info.epic, now)
        if quote is None:
            return close

        canli = (quote.bid + quote.ask) / 2.0

        # ─── BOZUK TICK KAPISI ────────────────────────────────────
        #
        # `check_tick` yazilmis, test edilmis ve HIC CAGRILMAMISTI
        # (2026-09-14 denetimi). Ayni sekilde config'teki
        # `max_price_deviation_pct` de kodda hic okunmuyordu.
        #
        # NEDEN ONEMLI: bozuk bir kotasyon buradan SINYALE sizar.
        # Referans fiyat yanlissa stop ve hedef de yanlis hesaplanir
        # (stop = giris - 3xATR), yani tek bir hatali tick butun
        # pozisyonu yanlis kurar. Emir yoneticisindeki %2 sapma kapisi
        # bunu YAKALAMAZ: o, sinyal fiyati ile broker fiyatini
        # kiyaslar ve ikisi de ayni bozuk tick'ten gelirse ikisi de
        # tutarli gorunur.
        #
        # SUPHELI TICK'TE KAPANISA DONULUR — emir engellenmez, cunku
        # tazelik kapisi zaten ayri calisiyor; burada yapilan sey
        # yalnizca GUVENILMEYEN fiyatla hesap yapmamak.
        rapor = check_tick(
            ticker=ticker, ts=quote.ts, price=canli, previous_close=close,
            max_staleness_seconds=self.config.data.max_staleness_seconds,
            max_deviation_pct=self.config.data.max_price_deviation_pct,
            reference=now,
        )
        if PRICE_OUTLIER in rapor.issues:
            log.warning(
                "%s kotasyonu supheli: canli %.4f vs kapanis %.4f (%%%.1f sapma) "
                "— kapanis kullaniliyor",
                ticker, canli, close, 100 * abs(canli - close) / close,
            )
            REGISTRY.increment("bozuk_tick")
            return close
        return canli

    def _context_extras(self, ticker: str, now: datetime) -> dict:
        """Stratejilerin ihtiyac duydugu EK baglam.

        NEDEN AYRI VE NEDEN KRITIK:
          earnings_drift, `sue` ve `days_since_filing` degerleri
          olmadan HICBIR sinyal uretmez (Bolum 10.1: SUE bilinmiyorsa
          karar verilmez). Backtest bu degerleri `_surprise_extras`
          ile dolduruyordu; orkestrator HIC DOLDURMUYORDU.

          Sonuc sessizdi: demo bir ay doner, tek islem acmaz ve bu
          "sinyal cikmadi" diye okunurdu — oysa strateji hic
          calisamiyordu. Backtest ile canlinin ayni kodu calistirmasi
          (Bolum 9.3) yalnizca STRATEJI kodu icin degil, ona verilen
          BAGLAM icin de gecerli.

        Surpriz kitabi yuklenemezse `sue` KONULMAZ — uydurulmus bir
        degerle islem yapmak, hic islem yapmamaktan kotudur.
        """
        extras: dict = {}
        day = now.date()

        # --- kazanc surprizi (earnings_drift) ---
        book = self._surprise_book()
        if book is not None:
            for offset in range(0, self._max_days_since_filing + 1):
                candidate = book.nearest(ticker, day - timedelta(days=offset), window_days=0)
                if candidate is not None:
                    extras["sue"] = candidate.sue
                    extras["days_since_filing"] = offset
                    break

        # --- yonetici kume alimi (insider_cluster) ---
        #
        # AYNI SESSIZ ARIZAYA KARSI: `earnings_drift` bir ay boyunca tek
        # islem acmamisti cunku orkestrator ona `sue` vermiyordu ve bu
        # "sinyal cikmadi" diye okunuyordu. Yeni strateji ayni hatayla
        # baslamasin diye baglam ILK GUNDEN baglaniyor.
        insider = self._insider_book()
        if insider is not None:
            hit = insider.get(ticker)
            if hit is not None:
                buyers, filed_offset = hit
                extras["insider_buyers"] = buyers
                extras["insider_days_since_filing"] = filed_offset

        return extras

    def _load_event_calendar(self) -> None:
        """Kazanc tarihlerini takvime yukler — BOSLUK RISKI KORUMASI.

        YAKALANAN ACIK (2026-09-14): `BlackoutChecker` kazanc
        penceresinde (aciklamadan 2 gun once, 1 gun sonra) pozisyon
        acmayi engeller ve kod yazilip test edilmisti. AMA TAKVIM
        BOMBOSTU — `add_events` hicbir yerden cagrilmiyordu. Olculdu:
        30 gunluk pencerede kayitli olay SIFIR.

        Yani olay tabanli korumalarin tamami kodda vardi ve HIC
        CALISMADI.

        NEDEN EN ONEMLI KORUMA: stop emri yalnizca piyasa ACIKKEN
        korur. Kazanc aciklamalari kapanistan SONRA yapilir ve ertesi
        gun fiyat bosluklu acilir. %20 asagi acilan bir hissede girisin
        %8 altindaki stop %20'de dolar — stop orada KORUMAZ.

        Pozisyonlarimiz 5-10 gun tutuluyor, yani her biri birden fazla
        gece disarida kaliyor. Aciklama penceresinden kacinmak, bosluk
        riskine karsi elimizdeki en etkili aractir.
        """
        today = now_utc().date()
        if self._earnings_cal_day == today:
            return

        path = Path(__file__).resolve().parents[1] / "data" / "earnings_calendar.json"
        if not path.exists():
            if self._earnings_cal_day is None:
                log.warning(
                    "kazanc takvimi yok (%s) — BOSLUK RISKI KORUMASI CALISMAZ. "
                    "Calistirin: ruki fetch_earnings_calendar", path,
                )
            self._earnings_cal_day = today
            return

        try:
            import json as _json

            from src.data.calendar import CalendarEvent

            ham = _json.loads(path.read_text())
            olaylar = []
            for ticker, gun in ham.items():
                try:
                    d = date.fromisoformat(gun)
                except (TypeError, ValueError):
                    continue
                # Saat bilinmiyor; aciklamalar tipik olarak kapanistan
                # SONRA yapilir. Kapanis saatine sabitlemek pencereyi
                # dogru tarafa kaydirir — sabaha koymak, aciklamadan
                # onceki gunu korumasiz birakirdi.
                olaylar.append(CalendarEvent(
                    kind="earnings",
                    name=f"{ticker} kazanc aciklamasi",
                    at_utc=datetime.combine(d, dtime(20, 0), tzinfo=_tz.utc),
                    ticker=ticker,
                ))
            self.calendar.clear_events()
            self.calendar.add_events(olaylar)
            self._earnings_cal_day = today
            yakin = sum(
                1 for e in olaylar
                if 0 <= (e.at_utc.date() - today).days <= 7
            )
            log.info(
                "kazanc takvimi yuklendi: %d olay (%d tanesi onumuzdeki 7 gunde "
                "— o sembollerde pozisyon ACILMAZ)", len(olaylar), yakin,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("kazanc takvimi yuklenemedi: %s", exc)
            self._earnings_cal_day = today

    def _insider_book(self):  # noqa: ANN202
        """Sembol -> (alici sayisi, dosyalamadan gecen gun).

        Bir kez yuklenir ve GUNLUK yeniden hesaplanir: pencere kayan
        90 gundur, yani dunun cevabi bugun gecerli degildir.

        SUNULMA tarihi belirleyicidir, islem tarihi degil — piyasa
        bilgiyi ancak dosyalama yayinlandiginda gorur. Islem tarihine
        gore hesaplamak ileri bakis hatasidir.
        """
        path = Path(__file__).resolve().parents[1] / "data" / "insider_buys.json"

        # ─── GUN DEGIL DOSYA DEGISIMI IZLENIR ─────────────────────
        #
        # Ilk surum gunde BIR KEZ hesapliyordu ve bu, veriyi surekli
        # bir gun geriden kullanmaya yol aciyordu:
        #
        #     02:12  kitap hesaplanir -> 0 aday (veri dunkuydu)
        #     08:11  bakim YENI veriyi indirir
        #            kitap bir daha hesaplanmaz, gun ayni
        #     13:30  borsa acilir, sistem DUNKU kitapla calisir
        #
        # Olculdu (2026-09-15): dosyada ATEC ve CELH icin taze CEO
        # dosyalamasi vardi, orkestrator "0 sembol" diyordu.
        #
        # Artik DOSYANIN DEGISIM ZAMANI izleniyor: bakim veriyi
        # tazeledigi anda kitap da tazelenir. Gun bazli tazeleme,
        # verinin gun icinde geldigi bir sistemde yanlis olcudur.
        try:
            damga = path.stat().st_mtime if path.exists() else None
        except OSError:
            damga = None
        if self._insider_stamp == damga and self._insider is not None:
            return self._insider or None

        today = now_utc().date()
        if not path.exists():
            if self._insider_day is None:
                log.warning(
                    "iceriden alim verisi yok (%s) — insider_cluster sinyal "
                    "URETEMEZ. Calistirin: ruki download_insider", path,
                )
            self._insider, self._insider_day, self._insider_stamp = False, today, damga
            return None

        try:
            import json
            from collections import defaultdict

            from src.data.insider import is_plausible

            # Parametreler STRATEJININ KENDISINDEN okunur, sabit
            # yazilmaz. `_max_days_since_filing`teki sessiz uyusmazlik
            # (strateji 7 gun kabul ederken orkestrator 3 gun geriye
            # bakiyordu) tam olarak bu yuzden yasanmisti.
            strat = next(
                (x for x in self.strategies if x.name == "insider_cluster"), None
            )
            if strat is None:
                self._insider, self._insider_day, self._insider_stamp = False, today, damga
                return None
            window = 90
            min_value = float(getattr(strat.params, "min_value_usd", 25_000.0))
            max_days = int(getattr(strat.params, "max_days_since_filing", 5))

            # YALNIZCA CEO SAYILIR — olcumun soyledigi bu.
            #
            # Once tum alicilar sayiliyordu; ayrilip olculdugunde
            # (2026-09-14) sinyalin tasiyicisinin CEO oldugu goruldu:
            #     en az 2 alici          Sharpe 0.74
            #     herhangi bir kidemli   Sharpe 1.48
            #     YALNIZCA CEO           Sharpe 1.75
            # CFO tek basina zayif (0.49), Yonetim Kurulu Baskani
            # eklemek DUSURUYOR (1.35).
            CEO_ANAHTAR = ("chief executive", "ceo", "president")

            buyers: dict[str, set] = defaultdict(set)
            newest: dict[str, date] = {}
            for row in json.loads(path.read_text()):
                if not is_plausible(row) or float(row.get("value_usd", 0)) < min_value:
                    continue
                if not any(k in (row.get("title") or "").lower() for k in CEO_ANAHTAR):
                    continue
                filed = date.fromisoformat(row["filed_date"])
                age = (today - filed).days
                if age < 0 or age > window:
                    continue
                t = row["ticker"]
                buyers[t].add(row["insider"])
                if t not in newest or filed > newest[t]:
                    newest[t] = filed

            book = {
                t: (len(people), (today - newest[t]).days)
                for t, people in buyers.items()
                if (today - newest[t]).days <= max_days
            }
            self._insider, self._insider_day, self._insider_stamp = book, today, damga
            log.info(
                "CEO alim kitabi: %d sembolde son %d gunde CEO dosyalamasi "
                "(%d gunluk pencere)", len(book), max_days, window,
            )
            return book or None
        except Exception as exc:  # noqa: BLE001
            log.warning("iceriden alim verisi okunamadi: %s", exc)
            self._insider, self._insider_day, self._insider_stamp = False, today, damga
            return None

    def _surprise_book(self):  # noqa: ANN202
        """Kazanc surprizi kitabi — bir kez yuklenir, bellekte kalir."""
        if self._surprises is not None:
            return self._surprises or None

        path = Path(__file__).resolve().parents[1] / "data" / "earnings_surprises.json"
        if not path.exists():
            log.warning(
                "kazanc surprizi verisi yok (%s) — earnings_drift sinyal URETEMEZ. "
                "Calistirin: ruki download_fundamentals", path,
            )
            self._surprises = False
            return None

        try:
            from src.data.fundamentals import load_surprise_book

            book = load_surprise_book(path)
            self._surprises = book
            log.info(
                "kazanc surprizi kitabi yuklendi: %d kayit",
                book.stats().get("surprizler", 0),
            )
            return book
        except Exception as exc:  # noqa: BLE001
            log.error("surpriz kitabi yuklenemedi: %s — earnings_drift susacak", exc)
            self._surprises = False
            return None

    # ------------------------------------------------------------------
    # Mutabakat ve durum
    # ------------------------------------------------------------------

    def _close_expired_positions(self, now: datetime) -> None:
        """Tutma penceresi dolan pozisyonlari kapatir (Bolum 9.3).

        Backtest motoruyla AYNI kural: sinyalin kendi
        `max_holding_days` degeri gecerlidir; sinyal bir sey
        soylemiyorsa pozisyona DOKUNULMAZ.

        Neden "soylemiyorsa dokunulmaz": kurtarilmis pozisyonlarin
        (`_recovery_signal`) `max_holding_days` degeri BOS birakilir,
        cunku o pozisyonun hangi tezle acildigi bilinmiyor. Bilmedigimiz
        bir tez icin uydurma bir sure koymak, pozisyonu keyfi bir anda
        kapatmak olur.
        """
        for ticker in list(self._time_exit_failed):
            if ticker not in self.paper.state.positions:
                del self._time_exit_failed[ticker]
                self._time_exit_alerted.pop(ticker, None)
        for ticker, position in list(self.paper.state.positions.items()):
            signal = getattr(position, "signal", None)
            limit = getattr(signal, "max_holding_days", None) if signal else None
            if limit is None or limit <= 0:
                continue

            entry_ts = getattr(position, "entry_ts", None)
            if entry_ts is None:
                continue

            held_days = (now - entry_ts).total_seconds() / 86400
            if held_days < float(limit):
                continue

            son = self._time_exit_failed.get(ticker)
            # Negatif fark = saat geri adim atti; o durumda bastirma, hemen dene.
            if son is not None and 0 <= (now - son).total_seconds() < _TIME_EXIT_RETRY_SECONDS:
                continue

            try:
                record = self.paper.close_position(ticker, reason="time")
            except Exception as exc:  # noqa: BLE001 — bir cikis tum dongu dusurmez
                self._time_exit_failed[ticker] = now
                son_alarm = self._time_exit_alerted.get(ticker)
                # Alarm ilk hatada, sonra hata surdukce en fazla 6 saatte bir; arasi loga.
                if son_alarm is None or not (
                    0 <= (now - son_alarm).total_seconds() < _TIME_EXIT_REALERT_SECONDS
                ):
                    self._time_exit_alerted[ticker] = now
                    self.notifier.critical(
                        f"{ticker} sure bazli cikisi basarisiz: {exc}",
                        source="time_exit",
                    )
                else:
                    log.warning("%s sure cikisi hala basarisiz: %s", ticker, exc)
                continue
            self._time_exit_failed.pop(ticker, None)
            self._time_exit_alerted.pop(ticker, None)

            if record is None:
                continue

            REGISTRY.increment("time_exits")
            log.info(
                "SURE CIKISI %s — %.1f gun tutuldu (limit %.1f), PnL %+.2f $",
                ticker, held_days, float(limit), record.pnl_usd,
            )

    def _maintain_trailing_stops(self, now: datetime) -> None:
        """Acik pozisyonlarin stoplarini ATR takibine gore ilerletir.

        UC KURAL:
          1. Stop ASLA geri cekilmez. Geri cekilebilen bir "takip"
             stop, kayip buyudukce riski genisletmektir.
          2. Yerel durum ancak broker ONAYLADIKTAN sonra guncellenir.
             Tersi, gerceklesmemis bir korumaya guvenmek olurdu.
          3. Basarisizlik SESSIZ GECILMEZ; alarm defterine duser.
        """
        positions = list(self.paper.state.positions.items())
        if not positions:
            return

        for ticker, position in positions:
            signal = getattr(position, "signal", None)
            if signal is None or getattr(signal, "trail_atr", None) is None:
                continue

            context = self._build_context(ticker, now)
            if context is None:
                continue

            atr = float(context.decision.get("atr_14") or 0.0)
            price = float(context.reference_price or 0.0)
            if atr <= 0 or price <= 0:
                continue

            new_stop = self._trailed_stop(position, signal, price, atr)
            if new_stop is None:
                continue

            # Daha once REDDEDILEN degere yeterince yakinsa deneme.
            # Esik ATR'nin %10'u: fiyat gercekten hareket ettiginde
            # yeni stop bundan fazla ilerler ve deneme kendiliginden
            # yeniden yapilir.
            son_red = self._rejected_stops.get(ticker)
            if son_red is not None and abs(new_stop - son_red) < atr * 0.10:
                continue

            deal_id = getattr(position, "broker_deal_id", None)
            if not deal_id:
                # Broker tarafinda kimlik yoksa guncelleme yapilamaz;
                # yerel stopu tek basina ilerletmek, var olmayan bir
                # korumaya guvenmektir.
                continue

            try:
                accepted = self.broker.update_stop(deal_id, new_stop)
            except Exception as exc:  # noqa: BLE001
                self.notifier.critical(
                    f"{ticker} takip stopu guncellenemedi: {exc}",
                    source="trailing",
                )
                continue

            if accepted:
                self._rejected_stops.pop(ticker, None)
                # ALAN ADI `stop`, `stop_price` DEGIL.
                #
                # `Signal.stop_price` ile `PaperPosition.stop` farkli
                # adlar tasiyor ve burasi yanlisini kullaniyordu. Kod
                # BUGUNE KADAR HIC CALISMADI: earnings_drift
                # `trail_atr` tanimlamaz, o yuzden dongu her seferinde
                # `continue` ediyordu. trend_breakout ilk pozisyonunu
                # acinca (2026-09-14 17:16) yol ilk kez yurudu,
                # AttributeError firlatti ve KILL SWITCH'i tetikledi —
                # yani tek bir yanlis alan adi tum sistemi durdurdu.
                position.stop = new_stop
                if self.position_store is not None:
                    self.position_store.save(
                        position, self.instruments.epic_for(ticker),
                    )
                REGISTRY.increment("trailing_stop_updates")
            else:
                # ─── REDDEDILEN DEGER HATIRLANIR ──────────────────
                #
                # Broker'in "hayir"i bir cevaptir; ayni degeri her
                # tikte yeniden sormak onu cevap saymamaktir.
                #
                # Olculdu (2026-09-14 17:25): ESTC icin istenen stop
                # 84.6987, giris 84.58 — girisin %0.14 ustunde. Broker
                # minimum stop mesafesi kuraliyla reddetti ve sistem
                # ayni degeri 5 saniyede bir yeniden denedi: dakikada
                # 12 bosuna broker cagrisi ve ayni uyari tekrar tekrar.
                #
                # Artik reddedilen deger kaydedilir ve stop ANLAMLI
                # olcude ilerlemeden tekrar denenmez. Fiyat gercekten
                # hareket ettiginde yeni deger zaten farkli olur ve
                # deneme kendiliginden yeniden yapilir.
                self._rejected_stops[ticker] = new_stop
                self.notifier.warning(
                    f"{ticker} takip stopunu broker reddetti "
                    f"(istenen {new_stop:.4f}) — pozisyon ESKI stopla duruyor. "
                    f"Stop anlamli olcude ilerlemeden tekrar denenmeyecek.",
                    source="trailing",
                )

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

    def _refresh_account_currency(self) -> None:
        """Hesap para birimini brokerden ogrenir ve kur koprusune bildirir.

        Baslangicta USD varsayiliyor. Demo hesabi CHF cikti; varsayimi
        duzeltmeden calismak, tum pozisyon boyutlarini kur farki kadar
        yanlis hesaplardi.

        Bir kez basarili olduktan sonra tekrar sorulmaz — hesap para
        birimi degismez.
        """
        if getattr(self, "_currency_known", False):
            return
        try:
            account = self.broker.get_account()
        except Exception as exc:  # noqa: BLE001
            log.debug("hesap para birimi okunamadi: %s", exc)
            return

        currency = (getattr(account, "currency", None) or "").upper()
        if not currency:
            return

        if currency != self.fx.account_currency:
            log.info(
                "hesap para birimi: %s (varsayilan %s degistirildi)",
                currency, self.fx.account_currency,
            )
            self.notifier.send(
                f"Hesap para birimi {currency}. Enstrumanlar farkli para "
                f"biriminde ise pozisyon boyutu kurla cevrilir.",
                source="fx",
            )
        self.fx = FxBridge(account_currency=currency)
        self._currency_known = True

    def _reconcile(self) -> None:
        self.state.last_reconcile_at = now_utc()
        self._refresh_account_currency()
        REGISTRY.beat("reconcile", self.config.execution.reconcile_interval_seconds * 3)

        local = [
            LocalPosition(
                broker_deal_id=p.broker_deal_id,
                ticker=ticker,
                epic=self.instruments.epic_for(ticker) or ticker,
                direction=p.signal.direction,
                size=p.size,
                entry_price=p.entry_price,
                stop_price=p.stop,
            )
            for ticker, p in self.paper.state.positions.items()
        ]
        # OTOMATIK DUZELTME BAGLANIR.
        #
        # ONCEDEN `apply_corrections` HIC GECILMIYORDU. `Reconciler`
        # uyusmazliklari "otomatik duzeltilebilir" diye isaretliyordu
        # ama duzeltmeyi yapacak fonksiyon hicbir zaman verilmiyordu,
        # yani isaret bir sey ifade etmiyordu.
        #
        # Sonucu GARANTI bir kilitlenmeydi: her pozisyonun brokerda
        # bracket'i var. Stop veya hedef doldugunda pozisyon brokerda
        # kapanir, yerelde ACIK kalir -> `missing_position`. Uyusmazlik
        # hicbir zaman duzeltilmedigi icin her mutabakat turunda tekrar
        # gorulur, `kill.pause()` her turda yeniden cagrilir ve sistem
        # BIR DAHA HIC pozisyon acamaz.
        #
        # Yani ilk stop/hedef dolumu sistemi kalici olarak durduruyordu.
        # Bu, 9 Eylul'de yasanan kilidin ayni ailesinden ikinci bir
        # kapidir: orada gec dolan emir, burada dolan bracket.
        report = self.reconciler.reconcile(local, self._apply_reconcile_corrections)
        if not report.is_clean:
            REGISTRY.increment("reconcile_mismatches", len(report.discrepancies))
            log.critical(report.summary())
            for line in report.corrected:
                log.warning("mutabakat duzeltmesi: %s", line)

    def _classify_closed_trade(self, position, record) -> None:  # noqa: ANN001
        """Kapanan her islemi SINIFLANDIRIR ve deftere yazar.

        KULLANICI TALEBI: "her alim satimdan sonra kendine analiz
        yapsin — neyi iyi yapti, neden hata yapti, sonra kendini
        gelistirsin."

        Ilk ikisi burada yapilir. UCUNCUSU KASITLI OLARAK YAPILMAZ.

        ─── NEDEN TEK ISLEMDEN PARAMETRE DEGISMEZ ────────────────────

        Bolum 17.6: "Ruki'nin kendi islemlerinden cikardigi ders,
        YouTube'dan cikardigi ders kadar supheyle karsilanir."

        Config `single_trade_influence: 0` diyor ve bu bir ihtiyat
        degil, ARITMETIK: olculen kazanma orani %51.2. Yani her iki
        islemden biri zaten kaybediyor. Tek bir kaybi "hata" sayip
        ayar degistirmek, gurultuye gore ayar degistirmektir — ve
        gurultu her seferinde baska yone isaret eder.

        Degisiklik kapisi 30 kapanmis islem (`min_cases_for_param_change`)
        ve o kapiyi `reflect` acar, orkestrator degil.

        ─── O HALDE BURADA NE OLUYOR ─────────────────────────────────

        Her islem A-E arasinda siniflandirilir ve gerekcesi deftere
        yazilir:
            A strateji mantigi  B rejim  C yurutme
            D boyutlandirma     E dogru karar kotu sonuc
        Siniflandirma BIRIKIR; 30 islem dolunca `reflect` oruntuyu
        arar. Tek islem bir veri noktasidir, bir ders degil.

        A kategorisi tek islemle ATANMAZ (taxonomy.py) — strateji
        mantigi hakkinda tek islemden cikarim yapmak tam olarak
        yasaklanan seydir.
        """
        if self.trade_store is None:
            return
        try:
            from src.reflect.taxonomy import ClassificationInputs, classify

            size_info = getattr(getattr(position, "risk_decision", None), "size", None)
            siniflandirma = classify(ClassificationInputs(
                trade=record,
                realized_slippage_usd=abs(position.entry_slippage * position.size),
                modeled_slippage_usd=float(position.spread_cost or 0.0),
                was_partial_fill=bool(getattr(position, "is_partial", False)),
                regime_at_entry=position.signal.regime.value,
                strategy_active_regimes={
                    r.value for st in self.strategies
                    if st.name == position.signal.strategy
                    for r in st.active_regimes()
                },
                risk_pct_used=(
                    float(getattr(size_info, "risk_account", 0.0) or 0.0)
                    / self.paper.state.equity
                    if self.paper.state.equity > 0 else 0.0
                ),
                risk_pct_limit=self.config.risk.risk_per_trade_pct,
            ))
            self.trade_store.record_classification(
                position.broker_deal_id, position.signal.ticker, siniflandirma,
            )
            log.info(
                "ISLEM ANALIZI %s: %s — %s",
                position.signal.ticker, siniflandirma.category.value,
                siniflandirma.rationale[:120],
            )
        except Exception as exc:  # noqa: BLE001 — analiz hatasi islemi bozmaz
            log.warning("%s islem analizi yapilamadi: %s", position.signal.ticker, exc)

    def _apply_reconcile_corrections(self, discrepancies, broker_positions) -> list[str]:  # noqa: ANN001
        """Otomatik duzeltilebilir uyusmazliklari giderir.

        TEK DOGRU KAYNAK BROKERDIR (Bolum 20.3): yerel defter ona
        uydurulur, tersi degil. Bu yuzden burasi brokere HICBIR emir
        gondermez — yalnizca yerel kaydi gerceklige esitler.

        Yalnizca `auto_correctable` isaretli olanlar islenir. Yon
        uyusmazligi ve stop'suz pozisyon kasten disaridadir: onlar
        sistemin durumu hakkinda temelden yanildigi anlamina gelir ve
        kill switch'e gider.
        """
        from src.execution.reconciler import DiscrepancyKind

        applied: list[str] = []
        local_by_deal = {
            p.broker_deal_id: (ticker, p)
            for ticker, p in self.paper.state.positions.items()
            if p.broker_deal_id
        }
        broker_by_deal = {p.broker_deal_id: p for p in broker_positions if p.broker_deal_id}

        for d in discrepancies:
            if not d.auto_correctable:
                continue
            entry = local_by_deal.get(d.identifier)
            if entry is None:
                continue
            ticker, position = entry

            if d.kind is DiscrepancyKind.MISSING_POSITION:
                # Brokerda yok -> bracket dolmus. Yerel defteri kapat,
                # brokere DOKUNMA (skip_broker): var olmayan bir deal'i
                # kapatmaya calismak en iyi ihtimalle hata doner.
                #
                # CIKIS FIYATI BROKERDEN SORULUR, TAHMIN EDILMEZ.
                #
                # Ilk surumde "bilmiyoruz, kotumser davranalim" diye
                # STOP fiyati yaziliyordu. Canlida olculdu ve YANLISTI:
                # DELL gercekte 508.55'ten kapanmisti, defter onu
                # 437.59'dan yazdi — PnL -56.45 yerine -173.70, 3.1 kat.
                #
                # Asil tehlike de bu degildi: HEDEF dolan bir islem de
                # stoptan yazilacakti, yani KAZANAN islem deftere
                # KAYBEDEN olarak gececekti. "Kotumser" olmak, sistematik
                # olarak yanlis olmanin mazereti degil — ozellikle o
                # defteri kalibrasyon ve `reflect` okuyorken.
                #
                # Broker TEK DOGRU KAYNAKTIR (Bolum 20.3) ve gerceklesen
                # sonucu zaten tutuyor.
                exit_price, kaynak = self._realized_exit_price(position)
                record = self.paper.close_position(
                    ticker, reason="broker", price=exit_price, skip_broker=True,
                )
                if record is not None:
                    REGISTRY.increment("reconcile_auto_closed")
                    applied.append(
                        f"{ticker} yerelde kapatildi (brokerda yok); "
                        f"cikis {exit_price:.2f} [{kaynak}], PnL {record.pnl_usd:+.2f}"
                    )

            elif d.kind is DiscrepancyKind.SIZE_MISMATCH:
                bpos = broker_by_deal.get(d.identifier)
                if bpos is None:
                    continue
                # Kismi dolum veya kismi kapanma: brokerdeki boyut dogrudur.
                onceki = position.size
                position.size = bpos.size
                if self.position_store is not None:
                    self.position_store.save(position, getattr(bpos, "epic", None))
                REGISTRY.increment("reconcile_size_synced")
                applied.append(
                    f"{ticker} boyut brokerla esitlendi: {onceki:.4f} -> {bpos.size:.4f}"
                )

        return applied

    def _broker_entry_price(self, ticker: str, deal_id: str | None) -> float | None:
        """Onayinda seviye olmayan giris dolumunun brokerdeki gercek fiyati.

        Yalnizca deal id ESLESIRSE fiyat dondurur: ayni epic'te baska bir
        pozisyonun fiyatini almak, olculmemis bir fiyati olculmus gibi
        yazmaktir. Bulunamazsa None — cagiran sinyal fiyatina duser ve
        kayma gozlemini ATLAR.
        """
        if not deal_id:
            return None
        for p in self.broker.get_positions():
            if p.broker_deal_id == deal_id and p.entry_price:
                return float(p.entry_price)
        log.warning("%s giris fiyati brokerde bulunamadi (deal %s)", ticker, deal_id)
        return None

    def _realized_exit_price(self, position) -> tuple[float, str]:  # noqa: ANN001
        """Kapanmis pozisyonun cikis fiyati ve o fiyatin NEREDEN geldigi.

        Sira, guvenilirlik sirasidir:

          1. BROKERIN GERCEKLESEN PnL'i — tek dogru kaynak. Hesap para
             biriminde gelir, enstruman birimine cevrilir ve ondan
             ima edilen cikis fiyati turetilir:

                 cikis = giris + (pnl_enstruman / (adet * yon))

          2. CANLI KOTASYON — broker gecmisi vermiyorsa en yakin
             tahmin. Stop'tan cok daha iyidir.

          3. GIRIS FIYATI — hicbir sey bilinmiyorsa. PnL sifir yazilir;
             bu, uydurma bir kar veya zarar yazmaktan durusttur.

        Donen ikinci deger kaynagi ADLANDIRIR: islem defterine bakan
        biri, o satirin olculmus mu tahmin mi oldugunu gorebilmeli.
        """
        deal_id = getattr(position, "broker_deal_id", None)
        size = float(getattr(position, "size", 0.0) or 0.0)
        entry = float(getattr(position, "entry_price", 0.0) or 0.0)
        sign = position.signal.direction.sign

        if deal_id and size > 0 and entry > 0:
            try:
                trade = self.broker.get_closed_trade(deal_id)
            except Exception as exc:  # noqa: BLE001
                log.warning("%s kapanis kaydi okunamadi: %s", position.signal.ticker, exc)
                trade = None
            if trade is not None:
                pnl = trade.pnl_account_ccy
                # Hesap -> enstruman para birimi. Kur bilinmiyorsa
                # cevirmek yerine bu kaynagi ATLA: yanlis kur, yanlis
                # PnL demektir ve sessizdir.
                rate = self._instrument_fx_rate(trade.currency)
                if rate is not None:
                    return entry + (pnl * rate) / (size * sign), "broker gerceklesen"
                log.warning(
                    "%s kapanis PnL'i %s biriminde ama kur bilinmiyor — atlandi",
                    position.signal.ticker, trade.currency,
                )

        # 2) CANLI KOTASYON. Broker gecmisi vermediyse en yakin tahmin
        #    budur; stop fiyatindan kiyasla cok daha iyidir.
        info = self.instruments.get(position.signal.ticker)
        if self.stream is not None and info is not None:
            quote = self.stream.cache.get(info.epic)
            if quote is not None and quote.bid and quote.ask:
                return (quote.bid + quote.ask) / 2.0, "canli kotasyon (tahmin)"

        # 3) HICBIR SEY BILINMIYOR. Giris fiyati yazilir, yani PnL sifir.
        #    Uydurma bir kar ya da zarar yazmaktan durusttur ve islem
        #    defterindeki kaynak etiketi bunu gorunur kilar.
        return entry, "bilinmiyor (PnL sifir yazildi)"

    def _instrument_fx_rate(self, account_currency: str) -> float | None:
        """1 hesap birimi kac enstruman birimi eder.

        `FxBridge` hesap para birimini zaten biliyor (broker baglanirken
        `_refresh_account_currency` ile ayarlanir). Brokerin bildirdigi
        para birimi ondan FARKLIYSA cevirmiyoruz: bu, hesap biriminin
        degistigi ama koprunun haberdar olmadigi anlamina gelir ve o
        durumda uydurma bir kur, uydurma bir PnL demektir.
        """
        instrument_ccy = self.config.capital.trading_currency
        if account_currency and account_currency.upper() != self.fx.account_currency:
            log.warning(
                "brokerin bildirdigi para birimi (%s) kopruden (%s) farkli — cevrilmedi",
                account_currency, self.fx.account_currency,
            )
            return None
        try:
            return self.fx.rate(instrument_ccy)
        except Exception as exc:  # noqa: BLE001
            log.debug("kur alinamadi (%s): %s", instrument_ccy, exc)
            return None

    def _portfolio_state(self, now: datetime) -> PortfolioState:
        return self.paper.state.to_portfolio_state(
            self.config, now, margin_rate_for=self.instruments.margin_rate_for
        )

    def _position_dicts(self) -> list[dict]:
        out = []
        for ticker, p in self.paper.state.positions.items():
            out.append({
                "ticker": ticker,
                "direction": p.signal.direction.value,
                "size": p.size,
                "entry_price": p.entry_price,
                "stop": p.stop,
                "target": p.target,
                "neden_calismali": p.signal.rationale.neden_calismali,
                "neden_yanilmis_olurum": p.signal.rationale.neden_yanilmis_olurum,
            })
        return out

    def _feed_age_seconds(self) -> float | None:
        """Durum ekrani icin besleme yasi.

        Akis varsa onun nabzi; yoksa (mock/backtest) tarama nabzi.
        Hicbiri atmadiysa None — "bilinmiyor", sifir degil.
        """
        if self.stream is not None:
            return self.stream.silence_seconds() if self.stream.heartbeat.last_message_at else None
        return self.feed.silence_seconds() if self.feed.last_message_at else None

    def status(self) -> SystemStatus:
        return SystemStatus(
            environment=self.config.environment.value,
            broker=self.broker.name,
            is_running=self._running,
            kill_switch_engaged=self.kill.is_engaged,
            is_paused=self.kill.is_paused,
            market_open=self.calendar.is_open(),
            equity=self.paper.state.equity,
            peak_equity=self.paper.state.peak_equity,
            open_positions=len(self.paper.state.positions),
            trades_this_week=self.paper.state.trades_this_week,
            # Canli akis varsa RAPORLANAN yas onun yasidir. Tarama
            # nabzini gostermek, akis kopmusken "besleme taze" yazmak
            # olurdu — durum ekraninin en yaniltici satiri.
            feed_age_seconds=self._feed_age_seconds(),
            last_reconcile_at=self.state.last_reconcile_at,
            last_error=self.state.last_error,
            uptime_seconds=REGISTRY.uptime_seconds,
        )

    def _pnl_report(self) -> str:
        m = self.paper.metrics()
        return (
            f"PnL — islem {m.trade_count}, kazanma orani %{m.win_rate * 100:.0f}\n"
            f"Ozkaynak: {m.initial_equity:.2f} $ -> {m.final_equity:.2f} $ "
            f"(%{m.total_return_pct * 100:+.2f})\n"
            f"Profit factor {m.profit_factor:.2f} | Maks drawdown %{m.max_drawdown_pct * 100:.2f}"
        )

    def _costs_report(self) -> str:
        m = self.paper.metrics()
        lines = [
            f"Odenen spread: {m.total_spread_paid:.2f} $",
            f"Toplam maliyet: {m.total_cost_paid:.2f} $",
        ]
        if abs(m.final_equity - m.initial_equity) > 1e-6:
            share = m.total_spread_paid / abs(m.final_equity - m.initial_equity) * 100
            lines.append(f"Spread / PnL: %{share:.0f}")
        lines.append(self.cost_tracker.report())
        return "\n".join(lines)

    def _calibration_report(self) -> str:
        c = evaluate_calibration(
            self.paper.state.calibration_predictions,
            self.paper.state.calibration_outcomes,
            self.config.leverage.calibration_min_trades,
        )
        return c.summary() + (f"\n{c.lock_reason}" if c.lock_reason else "")

    def _flatten(self) -> str:
        results = self.orders.flatten_all()
        for ticker in list(self.paper.state.positions):
            try:
                self.paper.close_position(ticker, "manual")
            except Exception:  # noqa: BLE001 — brokerda acik kalan pozisyon tum akisi dusurmez
                log.exception("%s flatten sonrasi yerel kapanis basarisiz", ticker)
        kapanan = sum(1 for r in results if r.status is OrderStatus.FILLED)
        msg = f"{kapanan} pozisyon piyasa emriyle kapatildi."
        if kapanan < len(results):
            msg += f" {len(results) - kapanan} pozisyon kapatilamadi/dogrulanamadi — brokeri kontrol et."
        return msg

    # ------------------------------------------------------------------
    # Yasam dongusu
    # ------------------------------------------------------------------

    def _on_kill(self, event) -> None:  # noqa: ANN001
        """Kill switch tetiklendiginde Bolum 11.7'nin sirasi uygulanir."""
        self.notifier.critical(f"KILL SWITCH: {event}")
        try:
            for order in self.broker.get_working_orders():
                self.broker.cancel_order(order.broker_order_id)
            basarisiz = []
            for position in self.broker.get_positions():
                result = self.broker.close_position(position.broker_deal_id)
                if getattr(result, "status", None) is not OrderStatus.FILLED:
                    basarisiz.append(
                        f"{position.ticker}: {getattr(result, 'reject_reason', None) or 'dolmadi'}"
                    )
            if basarisiz:
                self.notifier.critical(
                    "kill switch: kapatilamayan pozisyon(lar) — brokeri MANUEL kontrol et: "
                    + "; ".join(basarisiz)
                )
        except Exception:  # noqa: BLE001
            log.exception("kill switch temizligi kismen basarisiz — MANUEL KONTROL GEREKLI")
            self.notifier.critical(
                "kill switch temizligi basarisiz — brokeri MANUEL kontrol et"
            )

    def _write_heartbeat(self) -> None:
        try:
            HEARTBEAT_FILE.parent.mkdir(parents=True, exist_ok=True)
            HEARTBEAT_FILE.write_text(str(time.time()))
        except OSError as exc:
            log.debug("kalp atisi yazilamadi: %s", exc)

    def _install_signal_handlers(self) -> None:
        def handler(signum, frame):  # noqa: ANN001, ARG001
            log.info("sinyal %s alindi, duzgun kapatiliyor", signum)
            self._running = False

        try:
            signal.signal(signal.SIGTERM, handler)
            signal.signal(signal.SIGINT, handler)
        except ValueError:
            pass  # ana thread disinda calisirken

    def shutdown(self) -> None:
        self._running = False
        # Akis brokerden ONCE durur: ters sirada, kapanan oturumla
        # yeniden baglanmaya calisan bir thread geride kalirdi.
        if self.stream_client is not None:
            try:
                self.stream_client.stop()
            except Exception:  # noqa: BLE001
                log.warning("kotasyon akisi kapatilamadi")
        try:
            self.broker.disconnect()
        except Exception:  # noqa: BLE001
            log.warning("broker baglantisi kapatilamadi")
        self.notifier.send("Ruki durdu.")
        log.info("kapandi — %s", REGISTRY.snapshot())


def _f(value) -> float | None:  # noqa: ANN001
    if value is None or pd.isna(value):
        return None
    return float(value)


# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    # .env YUKLENIR.
    #
    # Betikler (verify_demo, status, ...) bunu kendileri yapiyordu ama
    # orkestrator yapmiyordu; dogrudan calistirildiginda "kimlik
    # bilgileri eksik" diye dusuyordu. Servis olarak da ayni sebeple
    # kalkamazdi — ve orada hata sessiz olurdu (log dosyasinda kalir).
    #
    # Ortamda zaten tanimli degiskenler EZILMEZ (override=False):
    # kabuktan verilen deger dosyadakinden onceliklidir.
    from pathlib import Path as _Path

    from dotenv import load_dotenv

    load_dotenv(_Path(__file__).resolve().parents[1] / ".env", override=False)

    parser = argparse.ArgumentParser(description="Ruki orkestratör")
    parser.add_argument("--env", required=True, choices=["paper", "demo", "live"])
    parser.add_argument("--broker", choices=["mock", "capital_com", "alpaca"])
    parser.add_argument("--iterations", type=int, help="N dongu sonra dur (test)")
    parser.add_argument("--tick", type=float, default=5.0, help="dongu araligi (sn)")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )

    # ORTAM KAPISI: config + RUKI_ENV + --env ucu birden ayni olmali.
    config = load_config(cli_env=args.env)
    if args.broker:
        config = config.model_copy(
            update={"capital": config.capital.model_copy(update={"broker": BrokerName(args.broker)})}
        )

    if config.environment is Environment.LIVE:
        log.warning("=" * 60)
        log.warning("CANLI ORTAM — GERCEK PARA. Kaldirac %.1fx, risk/islem %%%.1f",
                    config.leverage.max_leverage, config.risk.risk_per_trade_pct * 100)
        log.warning("=" * 60)

    orchestrator = Orchestrator(config)

    # Mock brokerda evren piyasalarini kur (anahtarsiz test icin).
    if isinstance(orchestrator.broker, MockBroker):
        for ticker in orchestrator.universe.tickers[:60]:
            orchestrator.broker.set_market(MockMarket(ticker, price=100.0))

    orchestrator.run(max_iterations=args.iterations, tick_seconds=args.tick)
    return 0


if __name__ == "__main__":
    sys.exit(main())
