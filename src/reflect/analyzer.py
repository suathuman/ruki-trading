"""Reflect analizcisi — Bolum 17'nin tum parcalarini tek akista birlestirir.

Akis:
    kapanmis islemler
      -> taksonomi (A-E siniflandirma)
      -> alfa ayristirma (kazancin ne kadari bizim)
      -> oruntu cikarma (kayiplar nerede yogunlasiyor)
      -> karsi-olgusal analiz (ne farkli olsaydi)
      -> parametre degisikligi KAPISI
      -> rapor

EN KRITIK SATIR: parametre degisikligi kapisi. Bolum 17.6:

  "Ruki'nin kendi islemlerinden cikardigi ders, YouTube'dan cikardigi
   ders kadar supheyle karsilanir. Ayni dogrulama hattina girer."

Bu yuzden `analyze()` hicbir parametre DEGISTIRMEZ. Yalnizca hipotez
uretir ve degisiklige izin olup olmadigini soyler. Degisikligi uygulamak
ayri, elle tetiklenen bir adimdir.
"""

from __future__ import annotations

import logging
from datetime import datetime

import pandas as pd

from src.backtest.metrics import TradeRecord, strategy_regime_matrix
from src.config.schema import RukiConfig
from src.reflect.attribution import Attribution, attribute_portfolio, attribute_trade
from src.reflect.clustering import ClusterReport, find_patterns
from src.reflect.counterfactual import CounterfactualPath, CounterfactualReport, run_all
from src.reflect.report import ReflectReport, filter_period, period_bounds
from src.reflect.taxonomy import (
    Classification,
    ClassificationInputs,
    ParameterChangeGuard,
    classify,
)
from src.signals.calibration import evaluate_calibration
from src.utils.timeutils import ensure_utc

log = logging.getLogger(__name__)


class ReflectAnalyzer:
    """Bolum 17'nin tek giris noktasi."""

    def __init__(self, config: RukiConfig) -> None:
        self.config = config
        self.guard = ParameterChangeGuard(
            min_cases=config.reflect.min_cases_for_param_change,
            cadence_days=config.reflect.param_change_cadence_days,
        )

    # ------------------------------------------------------------------

    def classify_trades(
        self,
        trades: list[TradeRecord],
        strategy_regimes: dict[str, set[str]] | None = None,
        slippage: dict[int, tuple[float, float]] | None = None,
        partial_fills: set[int] | None = None,
        risk_used: dict[int, float] | None = None,
    ) -> list[Classification]:
        """Kayiplari A-E kategorilerine ayirir.

        Args:
            strategy_regimes: strateji -> aktif rejim adlari. Rejim
                uyumsuzlugu (B kategorisi) bununla tespit edilir.
            slippage: islem indeksi -> (gerceklesen, modellenen) slipaj.
            partial_fills: kismi dolan islemlerin indeksleri.
            risk_used: islem indeksi -> kullanilan risk yuzdesi.
        """
        out: list[Classification] = []
        for i, trade in enumerate(trades):
            realized, modeled = (slippage or {}).get(i, (0.0, 0.0))
            out.append(
                classify(
                    ClassificationInputs(
                        trade=trade,
                        realized_slippage_usd=realized,
                        modeled_slippage_usd=modeled,
                        was_partial_fill=i in (partial_fills or set()),
                        regime_at_entry=trade.regime,
                        strategy_active_regimes=(strategy_regimes or {}).get(trade.strategy, set()),
                        risk_pct_used=(risk_used or {}).get(i, 0.0),
                        risk_pct_limit=self.config.risk.risk_per_trade_pct,
                    )
                )
            )
        return out

    def attribute(
        self,
        trades: list[TradeRecord],
        market_returns: dict[str, float] | None = None,
        betas: dict[str, float] | None = None,
        sector_returns: dict[str, float] | None = None,
    ):  # noqa: ANN201
        """Getiriyi piyasa / sektor / alfa bilesenlerine ayirir.

        Piyasa getirisi bilinmiyorsa beta bileseni 0 kabul edilir ve TUM
        getiri alfaya yazilir. Bu IYIMSER bir varsayimdir; rapor bunu
        acikca "veri yok" olarak isaretler ki alfa oldugundan buyuk
        gorunmesin.
        """
        attributions: list[Attribution] = []
        for t in trades:
            if t.entry_price <= 0 or t.size == 0:
                continue
            trade_return = (t.exit_price - t.entry_price) / t.entry_price
            if t.direction == "short":
                trade_return = -trade_return
            attributions.append(
                attribute_trade(
                    trade_return=trade_return,
                    market_return=(market_returns or {}).get(t.ticker, 0.0),
                    beta=(betas or {}).get(t.ticker, 1.0),
                    sector_return=(sector_returns or {}).get(t.ticker),
                    holding_days=t.holding_days,
                )
            )
        return attribute_portfolio(attributions)

    def find_patterns(self, trades: list[TradeRecord], snapshots: list[dict] | None = None) -> ClusterReport:
        """Kayiplarin yogunlastigi ozellik kesisimleri.

        Snapshot varsa 60-80 ozellik uzerinde; yoksa islem kaydindaki
        temel alanlar uzerinde calisir.
        """
        if not trades:
            return ClusterReport(min_sample=self.config.reflect.min_cases_for_param_change)

        rows = []
        for i, t in enumerate(trades):
            row = {
                "pnl_usd": t.pnl_usd,
                "holding_days": t.holding_days,
                "cost_usd": t.cost_usd,
                "confidence": t.confidence,
                "hour_utc": t.opened_at.hour if t.opened_at else None,
                "weekday": t.opened_at.weekday() if t.opened_at else None,
            }
            if snapshots and i < len(snapshots):
                for group in ("features", "market", "portfolio"):
                    for k, v in (snapshots[i].get(group) or {}).items():
                        if isinstance(v, (int, float)) and not isinstance(v, bool):
                            row[f"{group[:4]}_{k}"] = v
            rows.append(row)

        return find_patterns(
            pd.DataFrame(rows),
            min_sample=max(10, self.config.reflect.min_cases_for_param_change // 3),
            max_patterns=6,
        )

    def counterfactuals(
        self, trades: list[TradeRecord], paths: list[CounterfactualPath] | None = None
    ) -> CounterfactualReport:
        """Karsi-olgusal sorular.

        Yol verisi (MAE/MFE) yoksa muhafazakar bir yaklasim kullanilir:
        cikis fiyati hem en iyi hem en kotu nokta kabul edilir. Bu, stop
        genisletme senaryolarini kurtarmaz — yani analiz hicbir sahte
        iyilesme uretmez.
        """
        if not trades:
            return CounterfactualReport()
        if paths is None:
            paths = [
                CounterfactualPath(
                    trade=t,
                    mae_price=t.exit_price,
                    mfe_price=t.exit_price,
                    atr_at_entry=abs(t.entry_price - t.exit_price) or 1.0,
                )
                for t in trades
            ]
        return run_all(paths)

    # ------------------------------------------------------------------

    def analyze(
        self,
        trades: list[TradeRecord],
        equity_start: float,
        equity_end: float,
        peak_equity: float,
        reference: datetime | None = None,
        period_days: int = 7,
        all_time_predictions: list[float] | None = None,
        all_time_outcomes: list[int] | None = None,
        strategy_regimes: dict[str, set[str]] | None = None,
        snapshots: list[dict] | None = None,
        market_returns: dict[str, float] | None = None,
        betas: dict[str, float] | None = None,
        days_since_last_change: int | None = None,
        open_hypotheses: int = 0,
    ) -> ReflectReport:
        """Tam Reflect analizi. HICBIR PARAMETRE DEGISTIRMEZ."""
        start, end = period_bounds(reference, period_days)
        period_trades = filter_period(trades, start, end)

        classifications = self.classify_trades(period_trades, strategy_regimes)
        attribution = self.attribute(period_trades, market_returns, betas)
        clusters = self.find_patterns(trades, snapshots)   # oruntuler TUM gecmis uzerinde
        counterfactuals = self.counterfactuals(trades)

        calibration = evaluate_calibration(
            all_time_predictions or [t.confidence for t in trades],
            all_time_outcomes or [1 if t.pnl_usd > 0 else 0 for t in trades],
            self.config.leverage.calibration_min_trades,
        )

        allowed, reason = self.guard.evaluate(classifications, days_since_last_change)

        return ReflectReport(
            period_start=start,
            period_end=end,
            trades=period_trades,
            classifications=classifications,
            calibration=calibration,
            attribution=attribution,
            clusters=clusters,
            counterfactuals=counterfactuals,
            equity_start=equity_start,
            equity_end=equity_end,
            peak_equity=peak_equity,
            strategy_regime_matrix=strategy_regime_matrix(period_trades),
            open_hypotheses=open_hypotheses,
            parameter_change_allowed=allowed,
            parameter_change_reason=reason,
        )
