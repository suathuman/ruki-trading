"""Event-driven backtest motoru (Bolum 15.1).

TASARIM SOZLESMESI — bu motorun tum degeri buradan gelir:

  Canliyla AYNI strateji ve risk kodu kullanilir. Ayri kod yazilirsa
  backtest yalan soyler (Bolum 9.3). Bu dosyada tek bir strateji kurali
  veya risk limiti YENIDEN YAZILMAZ; hepsi src/strategies ve src/risk
  modullerinden cagirilir.

Neden event-driven, vektorel degil (Bolum 15.1):
  Vektorel backtest look-ahead bias'a cok aciktir. Bir pandas satirinda
  "bugun al, bugun sat" yazmak kolaydir ve o satirin gelecegi gordugunu
  fark etmek zordur. Event-driven motorda mumlar sirayla islenir ve
  strateji yalnizca `decision_frame`i (shift(1)) gorur.

Dolum modeli:
  - Giris: t mumunun ACILISI + slipaj. Karar t-1 kapanisinda verildi.
  - Stop/hedef: MUM ICI tetiklenir. Ayni mumda ikisi de vurulduysa
    KOTUMSER varsayim: once STOP. Bu varsayim backtest'i sistematik
    olarak kotu gosterir; tersi sistematik olarak yalan soyler.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import pandas as pd

from src.backtest.metrics import BacktestMetrics, TradeRecord, compute_metrics
from src.config.schema import RukiConfig
from src.core.types import Direction, MarketContext, Signal
from src.cost.filter import CostFilter
from src.cost.model import CostModel
from src.data.calendar import MarketCalendar
from src.features.indicators import decision_frame
from src.features.regime import detect_regime, ema_aligned
from src.risk.blackout import BlackoutChecker
from src.risk.engine import RiskEngine
from src.risk.killswitch import KillSwitch
from src.risk.limits import OpenPosition, PortfolioState
from src.risk.sizing import calculate_size
from src.signals.aggregator import Abstention, SignalAggregator
from src.signals.calibration import evaluate_calibration
from src.strategies.base import Strategy
from src.utils.timeutils import ensure_utc

log = logging.getLogger(__name__)


@dataclass
class BacktestPosition:
    """Backtest sirasindaki acik pozisyon."""

    signal: Signal
    size: float
    entry_price: float
    entry_ts: datetime
    stop: float
    target: float
    sector: str | None
    entry_cost: float
    spread_cost: float
    peak_price: float = 0.0
    """Giristen bu yana lehte gorulen en uc fiyat (takip stopun capasi)."""

    def update_trail(self, high: float, low: float, atr: float) -> None:
        """Takip stopu gunceller. Stop ASLA geri cekilmez.

        Geri cekilebilen bir "takip" stop, kayip buyudukce stopu
        genisletmek demektir — riski sinirlamanin tam tersi.
        """
        if self.signal.trail_atr is None or atr <= 0:
            return
        if self.signal.direction is Direction.LONG:
            self.peak_price = max(self.peak_price, high)
            candidate = self.peak_price - self.signal.trail_atr * atr
            self.stop = max(self.stop, candidate)
        else:
            self.peak_price = min(self.peak_price, low) if self.peak_price else low
            candidate = self.peak_price + self.signal.trail_atr * atr
            self.stop = min(self.stop, candidate)

    @property
    def notional(self) -> float:
        return abs(self.size * self.entry_price)

    def unrealized(self, price: float) -> float:
        return (price - self.entry_price) * self.signal.direction.sign * self.size


@dataclass
class BacktestConfig:
    initial_equity: float = 2000.0
    timeframe: str = "1d"
    slippage_atr_fraction: float = 0.05
    max_holding_days: float = 30.0
    warmup_bars: int = 220  # 200 EMA + pay
    require_session_open: bool = False  # gunluk mumlarda seans karartmasi anlamsiz
    solo_mode: bool = False
    """TEK STRATEJI olcumu (Bolum 9.1: "her biri bagimsiz, KENDI backtest
    performansi olculen modul").

    Neden ayri bir mod gerekiyor:
      Kalibre guven, islemin tutma OLASILIGIDIR ve Bolum 2.3'e gore iyi
      sistemler %45-58 isabetle calisir. Yani saglikli bir tekil sinyalin
      guveni ~0.5 civarindadir. Bolum 10'un 0.65 esigi ise Σ(agirlik x
      guven) uzerinedir — yani tanimi geregi bir KONFLUENS esigidir: iki
      bagimsiz strateji ayni yonu gosterdiginde (0.55 + 0.55 = 1.10)
      asilir, tek strateji tek basina asamaz.

      Bu, uretimde dogru davranistir (Bolum 10.1: gunde 0-2 sinyal).
      Ama Faz 1 kapisi her stratejinin KENDI profit factor'unu olcmeyi
      sart kosar. Konfluens esigi acikken tek strateji hic islem
      actiramaz ve olculemez.

      solo_mode=True: konfluens esigi devre disi; stratejinin kendi giris
      kosullari, maliyet filtresi ve risk motoru zinciri aynen calisir.
      Olculen sey stratejinin HAM edge'idir."""


@dataclass
class BacktestResult:
    metrics: BacktestMetrics
    trades: list[TradeRecord]
    equity_curve: list[float]
    timestamps: list[datetime]
    signals_generated: int
    signals_rejected_cost: int
    signals_rejected_risk: int
    abstentions: int
    rejection_breakdown: dict = field(default_factory=dict)

    def summary(self) -> str:
        return (
            f"{self.metrics.report()}\n"
            f"  Sinyal hunisi: {self.signals_generated} aday -> {self.abstentions} cekimser, "
            f"{self.signals_rejected_cost} maliyet reddi, "
            f"{self.signals_rejected_risk} risk reddi, "
            f"{self.metrics.trade_count} islem"
        )


class BacktestEngine:
    """Cok sembollü, event-driven backtest."""

    def __init__(
        self,
        config: RukiConfig,
        strategies: list[Strategy],
        calendar: MarketCalendar,
        bt_config: BacktestConfig | None = None,
        sectors: dict[str, str] | None = None,
    ) -> None:
        self.config = config
        self.strategies = strategies
        self.calendar = calendar
        self.bt = bt_config or BacktestConfig(initial_equity=config.capital.initial_equity_usd)
        self.sectors = sectors or {}

        # --- CANLIYLA AYNI BILESENLER ---
        self.cost_model = CostModel(config.cost)
        self.cost_filter = CostFilter(self.cost_model, config.cost.min_edge_to_cost_ratio)
        threshold = 0.0 if (bt_config and bt_config.solo_mode) else config.signals.confluence_threshold
        self.aggregator = SignalAggregator(
            threshold,
            {name: entry.weight for name, entry in config.strategies.items()},
            # CANLIYLA AYNI: muafiyet backtest'te de uygulanmali, yoksa
            # olculen strateji ile calisan strateji ayrisir (Bolum 9.3).
            strategy_regimes={s.name: set(s.active_regimes()) for s in strategies},
        )
        self.kill = KillSwitch()
        self.risk = RiskEngine(config, BlackoutChecker(config.blackouts, calendar), self.kill)
        self._eval_time_cache: dict[datetime, datetime] = {}

        # Yapisal olarak sessiz strateji varsa BASLANGICTA gurultu cikar.
        # Sessizce hic sinyal uretmeyen bir stratejiyi backtest'te "kotu"
        # diye yorumlamak, hic denenmemis bir stratejiyi mahkum etmektir.
        if not self.bt.solo_mode:
            self.aggregator.assert_no_mute_strategies(
                {s.name: s.max_confidence() for s in strategies}
            )

    # ------------------------------------------------------------------

    def run(
        self,
        data: dict[str, pd.DataFrame],
        benchmark: pd.DataFrame | None = None,
        vix: pd.DataFrame | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> BacktestResult:
        """Backtest kos.

        Args:
            data: ticker -> mum cercevesi (ts, ohlcv), UTC sirali.
            benchmark: endeks mumlari (kriz rejimi ve goreli guc icin).
            vix: VIX mumlari (kriz rejimi icin).
        """
        prepared = self._prepare(data)
        if not prepared:
            raise ValueError("hicbir sembol icin yeterli veri yok")

        timeline = self._build_timeline(prepared, start, end)
        if not timeline:
            raise ValueError("zaman cizgisi bos")

        bench_ctx = self._benchmark_context(benchmark, vix)

        equity = self.bt.initial_equity
        peak_equity = equity
        positions: dict[str, BacktestPosition] = {}
        closed: list[TradeRecord] = []
        equity_curve: list[float] = []
        daily_returns: list[float] = []
        calibration_preds: list[float] = []
        calibration_outs: list[int] = []

        signals_generated = abstentions = rejected_cost = rejected_risk = 0
        rejection_breakdown: dict[str, int] = {}
        week_start = None
        trades_this_week = 0
        pnl_today = pnl_week = 0.0
        current_day = None
        prev_equity = equity

        for ts in timeline:
            # --- gun / hafta sinirlari ---
            day = ts.date()
            if current_day is not None and day != current_day:
                daily_returns.append((equity - prev_equity) / prev_equity if prev_equity > 0 else 0.0)
                prev_equity = equity
                pnl_today = 0.0
            current_day = day

            iso_week = ts.isocalendar()[:2]
            if week_start != iso_week:
                week_start = iso_week
                trades_this_week = 0
                pnl_week = 0.0

            # --- 1) ACIK POZISYONLARI GUNCELLE (once cikislar) ---
            for ticker in list(positions):
                bar = self._bar_at(prepared, ticker, ts)
                if bar is None:
                    continue
                record = self._try_exit(positions[ticker], bar, ts)
                if record is not None:
                    closed.append(record)
                    equity += record.pnl_usd
                    pnl_today += record.pnl_usd
                    pnl_week += record.pnl_usd
                    calibration_preds.append(positions[ticker].signal.confidence)
                    calibration_outs.append(1 if record.pnl_usd > 0 else 0)
                    del positions[ticker]

            peak_equity = max(peak_equity, equity)
            equity_curve.append(equity)

            # --- 2) YENI SINYALLER ---
            calibration = evaluate_calibration(
                calibration_preds, calibration_outs, self.config.leverage.calibration_min_trades
            )
            state = PortfolioState(
                equity=equity,
                peak_equity=peak_equity,
                positions=[
                    OpenPosition(
                        p.signal.ticker, p.signal.direction, p.size, p.entry_price, p.stop,
                        p.sector, p.entry_ts, self.config.risk.default_margin_rate,
                    )
                    for p in positions.values()
                ],
                realized_pnl_today=pnl_today,
                realized_pnl_week=pnl_week,
                trades_this_week=trades_this_week,
                as_of=ts,
            )

            # Hesap kapaliysa hicbir sembolu degerlendirme (erken cikis).
            if self.risk.limits.account_breaches(state):
                continue

            for ticker, frame in prepared.items():
                if ticker in positions:
                    continue
                ctx = self._context(ticker, frame, ts, bench_ctx)
                if ctx is None:
                    continue

                raw_signals = [
                    s for strat in self.strategies if (s := self._safe_evaluate(strat, ctx)) is not None
                ]
                if not raw_signals:
                    continue
                signals_generated += 1

                merged = self.aggregator.aggregate(ctx, raw_signals, self.config.data.max_spread_multiple)
                if isinstance(merged, Abstention):
                    abstentions += 1
                    continue

                signal = merged.signal
                sector = self.sectors.get(ticker)
                regime_state = detect_regime(
                    ctx.feature("adx"), ctx.feature("atr_percentile"),
                    ema_aligned(ctx.feature("ema_9"), ctx.feature("ema_21"), ctx.feature("ema_50")),
                    bench_ctx["vix"].get(ts), bench_ctx["index_return"].get(ts),
                )

                # --- ZINCIR SIRASI (Bolum 4 mimari semasi) ---
                #   sinyal birlestirme -> MALIYET FILTRESI -> RISK MOTORU
                # Risk motoru zincirin SONUNDADIR ve mutlak veto yetkisine
                # sahiptir (Bolum 4 altin kurali). Maliyet filtresi once
                # gelir cunku maliyeti karsilamayan bir sinyalin risk
                # butcesi harcamasi anlamsizdir.
                #
                # Maliyet filtresi bir boyut ister; bunun icin saf
                # `calculate_size` cagirilir. Bu GECICI boyuttur — nihai
                # boyut ve tum vetolar risk motorundan gelir.
                provisional = calculate_size(
                    signal=signal,
                    equity=state.equity,
                    cfg=self.config.risk,
                    margin_rate=self.config.risk.default_margin_rate,
                    regime_multiplier=regime_state.size_multiplier,
                )
                if not provisional.is_viable:
                    rejected_risk += 1
                    rejection_breakdown["size_not_viable"] = rejection_breakdown.get("size_not_viable", 0) + 1
                    continue

                cost_decision = self.cost_filter.evaluate(
                    signal, provisional.size,
                    atr=ctx.feature("atr_14"),
                    expected_holding_days=min(self.bt.max_holding_days, 5.0),
                )
                if not cost_decision.passed:
                    rejected_cost += 1
                    continue

                decision = self.risk.evaluate(
                    signal=signal,
                    state=state,
                    calibration=calibration,
                    sector=sector,
                    margin_rate=self.config.risk.default_margin_rate,
                    regime_multiplier=regime_state.size_multiplier,
                    realized_vol_annual=ctx.feature("realized_vol_20"),
                    at=self._evaluation_time(ts),
                )
                if not decision.approved:
                    rejected_risk += 1
                    code = decision.reject_code.value if decision.reject_code else "unknown"
                    rejection_breakdown[code] = rejection_breakdown.get(code, 0) + 1
                    continue
                assert decision.size is not None  # onaylanan karar her zaman boyut tasir

                position = self._open(signal, decision.size.size, ctx, sector, cost_decision)
                if position is not None:
                    positions[ticker] = position
                    trades_this_week += 1
                    # Giris t mumunun ACILISINDA dolar; mumun geri kalan
                    # araligi (dip/tepe) dolumdan SONRA gerceklesir. Bu
                    # yuzden stop/hedef giris mumunda da gecerlidir.
                    entry_bar = self._bar_at(prepared, ticker, ts)
                    if entry_bar is not None:
                        record = self._try_exit(position, entry_bar, ts, entry_bar=True)
                        if record is not None:
                            closed.append(record)
                            equity += record.pnl_usd
                            pnl_today += record.pnl_usd
                            pnl_week += record.pnl_usd
                            calibration_preds.append(position.signal.confidence)
                            calibration_outs.append(1 if record.pnl_usd > 0 else 0)
                            del positions[ticker]
                            peak_equity = max(peak_equity, equity)
                            equity_curve[-1] = equity  # bu mumun noktasi
                    state = self._refresh_state(state, positions, equity, peak_equity, pnl_today, pnl_week, trades_this_week, ts)

        # --- kalan pozisyonlari kapat ---
        final_ts = timeline[-1]
        for ticker, pos in list(positions.items()):
            bar = self._bar_at(prepared, ticker, final_ts)
            price = float(bar["bar_close"]) if bar is not None else pos.entry_price
            record = self._close(pos, price, final_ts, "time")
            closed.append(record)
            equity += record.pnl_usd
        if positions:
            equity_curve.append(equity)

        days = (timeline[-1] - timeline[0]).total_seconds() / 86400
        metrics = compute_metrics(closed, equity_curve, self.bt.initial_equity, days, daily_returns)
        return BacktestResult(
            metrics=metrics,
            trades=closed,
            equity_curve=equity_curve,
            timestamps=timeline,
            signals_generated=signals_generated,
            signals_rejected_cost=rejected_cost,
            signals_rejected_risk=rejected_risk,
            abstentions=abstentions,
            rejection_breakdown=rejection_breakdown,
        )

    # ------------------------------------------------------------------
    # Yardimcilar
    # ------------------------------------------------------------------

    def _safe_evaluate(self, strategy: Strategy, ctx: MarketContext) -> Signal | None:
        """Bir stratejinin patlamasi tum backtest'i durdurmamali."""
        try:
            return strategy.evaluate(ctx)
        except Exception:  # noqa: BLE001
            log.exception("%s stratejisi %s icin patladi", strategy.name, ctx.ticker)
            return None

    def _prepare(self, data: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
        """Her sembol icin karar cercevesi hesaplar (shift(1) uygulanmis)."""
        out: dict[str, pd.DataFrame] = {}
        for ticker, df in data.items():
            if df is None or len(df) < self.bt.warmup_bars:
                log.info("%s atlandi: %d mum, isinma icin %d gerekiyor", ticker, len(df) if df is not None else 0, self.bt.warmup_bars)
                continue
            frame = df.sort_values("ts").reset_index(drop=True)
            dec = decision_frame(frame)
            dec["ts"] = frame["ts"]
            dec["bar_open"] = frame["open"]
            dec["bar_high"] = frame["high"]
            dec["bar_low"] = frame["low"]
            dec["bar_close"] = frame["close"]
            out[ticker] = dec.set_index("ts", drop=False)
        return out

    def _build_timeline(
        self, prepared: dict[str, pd.DataFrame], start: datetime | None, end: datetime | None
    ) -> list[datetime]:
        stamps: set = set()
        for frame in prepared.values():
            stamps.update(frame.index[self.bt.warmup_bars :])
        timeline = sorted(stamps)
        if start:
            timeline = [t for t in timeline if t >= ensure_utc(start)]
        if end:
            timeline = [t for t in timeline if t <= ensure_utc(end)]
        return timeline

    def _benchmark_context(self, benchmark: pd.DataFrame | None, vix: pd.DataFrame | None) -> dict:
        index_return: dict = {}
        vix_map: dict = {}
        bench_close: dict = {}
        if benchmark is not None and not benchmark.empty:
            b = benchmark.sort_values("ts").reset_index(drop=True)
            rets = b["close"].pct_change()
            for ts, r, c in zip(b["ts"], rets, b["close"], strict=True):
                index_return[ts] = None if pd.isna(r) else float(r)
                bench_close[ts] = float(c)
        if vix is not None and not vix.empty:
            v = vix.sort_values("ts").reset_index(drop=True)
            for ts, c in zip(v["ts"], v["close"], strict=True):
                vix_map[ts] = float(c)
        return {"index_return": index_return, "vix": vix_map, "bench_close": bench_close}

    def _evaluation_time(self, ts: datetime) -> datetime:
        """Mum zaman damgasini GERCEK karar anina cevirir.

        Gunluk mumlarin zaman damgasi gece yarisi UTC'dir; o anda borsa
        kapalidir ve seans karartmalari (Bolum 11.4) her sinyali reddeder.
        Oysa gunluk bir sinyalin gercek karar ani, o gunun seansinin
        acilisidir.

        Karar ani = seans acilisi + session_open_minutes: yani ilk 5
        dakika karartmasinin bittigi, en erken YASAL giris ani.

        MODELLEME SAPMASI (bilerek kabul, Bolum 7.3 ruhu): dolum fiyati
        olarak gunluk mumun ACILISI kullaniliyor, ama gercek giris 5 dk
        sonra olacak. Bu fark shadow mode'da olculur; slipaj modeli de
        bunu kismen telafi eder.
        """
        if self.bt.timeframe != "1d":
            return ts
        cached = self._eval_time_cache.get(ts)
        if cached is not None:
            return cached
        day = ts.date()
        sessions = self.calendar.sessions_between(day, day)
        if not sessions:
            resolved = ts
        else:
            resolved = sessions[0].open_utc + timedelta(
                minutes=self.config.blackouts.session_open_minutes + 1
            )
        self._eval_time_cache[ts] = resolved
        return resolved

    def _bar_at(self, prepared: dict[str, pd.DataFrame], ticker: str, ts: datetime):  # noqa: ANN202
        frame = prepared.get(ticker)
        if frame is None or ts not in frame.index:
            return None
        return frame.loc[ts]

    def _context(
        self, ticker: str, frame: pd.DataFrame, ts: datetime, bench: dict
    ) -> MarketContext | None:
        if ts not in frame.index:
            return None
        row = frame.loc[ts]
        if pd.isna(row.get("atr_14")) or pd.isna(row.get("prev_close")):
            return None

        regime_state = detect_regime(
            adx=_f(row.get("adx")),
            atr_percentile=_f(row.get("atr_percentile")),
            ema_stack_aligned=ema_aligned(_f(row.get("ema_9")), _f(row.get("ema_21")), _f(row.get("ema_50"))),
            vix=bench["vix"].get(ts),
            index_daily_return=bench["index_return"].get(ts),
            bb_width=_f(row.get("bb_width")),
        )
        return MarketContext(
            ticker=ticker,
            ts=ts,
            decision=row,
            regime=regime_state.regime,
            sector=self.sectors.get(ticker),
            reference_price=float(row["bar_open"]),  # giris: t mumunun ACILISI
        )

    def _open(
        self, signal: Signal, size: float, ctx: MarketContext, sector: str | None, cost_decision
    ) -> BacktestPosition | None:
        """Pozisyon ac. Giris fiyati acilis + slipaj."""
        atr = ctx.feature("atr_14") or 0.0
        slip = atr * self.bt.slippage_atr_fraction
        fill = signal.entry_price + signal.direction.sign * slip
        if fill <= 0:
            return None
        # Slipaj sonrasi stop yanlis tarafa dustuyse islem gecersiz.
        if (signal.direction is Direction.LONG and fill <= signal.stop_price) or (
            signal.direction is Direction.SHORT and fill >= signal.stop_price
        ):
            return None
        return BacktestPosition(
            signal=signal, size=size, entry_price=fill, entry_ts=ctx.ts,
            stop=signal.stop_price, target=signal.target_price, sector=sector,
            entry_cost=cost_decision.cost_usd, spread_cost=cost_decision.cost.spread_usd,
            peak_price=fill,
        )

    def _try_exit(
        self, pos: BacktestPosition, bar, ts: datetime, entry_bar: bool = False  # noqa: ANN001
    ) -> TradeRecord | None:
        """Mum ici stop/hedef tetiklemesi.

        KOTUMSER VARSAYIM: ayni mumda hem stop hem hedef vurulduysa STOP
        once tetiklenmis sayilir. Gercekte hangisinin once oldugunu
        gunluk mumdan bilemeyiz; iyimser varsaymak backtest'i sistematik
        olarak yalanci yapar.
        """
        high, low = float(bar["bar_high"]), float(bar["bar_low"])
        is_long = pos.signal.direction is Direction.LONG

        # Stop kontrolu takip GUNCELLEMESINDEN ONCE yapilir: mum icinde
        # once dip mi goruldu tepe mi bilinmez, bu yuzden KOTUMSER
        # varsayim — mevcut stop bu mumda tetiklenmis olabilir.
        stop_hit = low <= pos.stop if is_long else high >= pos.stop
        target_hit = high >= pos.target if is_long else low <= pos.target

        if stop_hit:
            return self._close(pos, pos.stop, ts, "stop")
        if target_hit:
            return self._close(pos, pos.target, ts, "target")

        # Stop tetiklenmediyse takip stopu yukari cek (asla asagi degil).
        atr = bar.get("atr_14")
        if atr is not None and not pd.isna(atr):
            pos.update_trail(high, low, float(atr))

        if entry_bar:
            # Giris mumunda sure bazli cikis yok (held=0); kapanis cikisi sonraki mumlarda.
            return None

        # Sure bazli cikis: sinyalin kendi penceresi varsa O gecerlidir.
        # Motorun genel `max_holding_days` degeri bir ust sinirdir.
        held = (ts - pos.entry_ts).total_seconds() / 86400
        limit = self.bt.max_holding_days
        if pos.signal.max_holding_days is not None:
            limit = min(limit, pos.signal.max_holding_days)
        if held >= limit:
            return self._close(pos, float(bar["bar_close"]), ts, "time")
        return None

    def _close(self, pos: BacktestPosition, exit_price: float, ts: datetime, reason: str) -> TradeRecord:
        holding_days = max(0.0, (ts - pos.entry_ts).total_seconds() / 86400)
        gross = (exit_price - pos.entry_price) * pos.signal.direction.sign * pos.size
        financing = self.cost_model.financing_cost(pos.notional, holding_days, pos.signal.direction)
        borrow = self.cost_model.borrow_cost(pos.notional, holding_days, pos.signal.direction)
        total_cost = pos.entry_cost + financing + borrow
        return TradeRecord(
            ticker=pos.signal.ticker,
            strategy=pos.signal.strategy,
            regime=pos.signal.regime.value,
            direction=pos.signal.direction.value,
            pnl_usd=gross - total_cost,
            entry_price=pos.entry_price,
            exit_price=exit_price,
            size=pos.size,
            holding_days=holding_days,
            cost_usd=total_cost,
            spread_usd=pos.spread_cost,
            exit_reason=reason,
            confidence=pos.signal.confidence,
            opened_at=pos.entry_ts,
            closed_at=ts,
        )

    def _refresh_state(self, state, positions, equity, peak, pnl_today, pnl_week, trades_week, ts):  # noqa: ANN001
        return PortfolioState(
            equity=equity, peak_equity=peak,
            positions=[
                OpenPosition(
                    p.signal.ticker, p.signal.direction, p.size, p.entry_price, p.stop,
                    p.sector, p.entry_ts, self.config.risk.default_margin_rate,
                )
                for p in positions.values()
            ],
            realized_pnl_today=pnl_today, realized_pnl_week=pnl_week,
            trades_this_week=trades_week, as_of=ts,
        )


def _f(value) -> float | None:  # noqa: ANN001
    if value is None or pd.isna(value):
        return None
    return float(value)
