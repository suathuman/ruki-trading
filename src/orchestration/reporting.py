"""Raporlama/durum metotlari (tasima: davranis degisikligi yok)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from src.monitoring.metrics import REGISTRY
from src.monitoring.status import SystemStatus, format_positions
from src.risk.limits import PortfolioState
from src.signals.calibration import evaluate_calibration


class ReportingMixin:
    """Raporlama/durum metotlari (tasima: davranis degisikligi yok)."""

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

    def _portfolio_state(self, now: datetime) -> PortfolioState:
        state = self.paper.state.to_portfolio_state(
            self.config, now, margin_rate_for=self.instruments.margin_rate_for
        )
        self._persist_if_counter_keys_rolled()
        # ACIK ZARAR KAPILARDA GORUNUR (yalniz sikilastirir): defter ozkaynagina
        # brokerin bildirdigi gerceklesmemis zarar eklenir; kar ASLA eklenmez
        # ve tepe degismez. Bilinmeyen/None/NaN -> 0.
        # YALNIZ HALA YERELDE TUTULAN pozisyonlarin girdileri sayilir: kapanan
        # pozisyonun zarari deftere yazildi, cache bayatken tekrar sayilmaz.
        cache = getattr(self, "_unrealized_by_deal", None) or {}
        unrealized = 0.0
        for p in self.paper.state.positions.values():
            u = cache.get(p.broker_deal_id) if p.broker_deal_id else None
            if u is not None and u == u and u < 0:
                unrealized += u
        if unrealized < 0:
            state = replace(state, equity=state.equity + unrealized)
        return state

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
