"""Sistem durumu — kanal bagimsiz.

Bu sinif eskiden `telegram_bot.py` icindeydi ve Telegram'in `/status`
komutunu besliyordu. Telegram kaldirildiginda birlikte silinmedi:
durum raporu bir KANALIN degil SISTEMIN ozelligidir. Ayni nesne
simdi CLI (`scripts/status.py`) ve dashboard tarafindan okunuyor.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from src.utils.timeutils import fmt_display


@dataclass
class SystemStatus:
    """`/status` komutunun okudugu anlik durum."""

    environment: str
    broker: str
    is_running: bool
    kill_switch_engaged: bool
    is_paused: bool
    market_open: bool
    equity: float
    peak_equity: float
    open_positions: int
    trades_this_week: int
    feed_age_seconds: float | None = None
    last_reconcile_at: datetime | None = None
    last_error: str | None = None
    uptime_seconds: float = 0.0

    @property
    def drawdown_pct(self) -> float:
        if self.peak_equity <= 0:
            return 0.0
        return max(0.0, (self.peak_equity - self.equity) / self.peak_equity)

    def render(self) -> str:
        state = (
            "KILL SWITCH DEVREDE" if self.kill_switch_engaged
            else "DURAKLATILDI" if self.is_paused
            else "calisiyor" if self.is_running
            else "durdu"
        )
        lines = [
            f"RUKI DURUM — {state}",
            f"Ortam: {self.environment} | Broker: {self.broker}",
            f"Borsa: {'acik' if self.market_open else 'kapali'}",
            f"Ozkaynak: {self.equity:.2f} $ (drawdown %{self.drawdown_pct * 100:.1f})",
            f"Acik pozisyon: {self.open_positions} | Bu hafta islem: {self.trades_this_week}",
        ]
        if self.feed_age_seconds is not None:
            flag = "  ← BAYAT" if self.feed_age_seconds > 5 else ""
            lines.append(f"Feed gecikmesi: {self.feed_age_seconds:.1f} sn{flag}")
        if self.last_reconcile_at:
            lines.append(f"Son mutabakat: {fmt_display(self.last_reconcile_at)}")
        if self.uptime_seconds:
            lines.append(f"Calisma suresi: {self.uptime_seconds / 3600:.1f} saat")
        lines.append(f"Son hata: {self.last_error or 'yok'}")
        return "\n".join(lines)


def format_positions(positions: list[dict]) -> str:
    """`/positions` — acik pozisyonlar VE GEREKCELERI (Bolum 19.1).

    Gerekceyi gostermek kasitli: pozisyona bakip "bunu neden actim"
    diye sormak zorunda kalmak, ex-ante gerekce disiplininin (Bolum
    17.1) gunluk hayattaki karsiligidir.
    """
    if not positions:
        return "Acik pozisyon yok."
    lines = [f"ACIK POZISYONLAR ({len(positions)})", "─" * 40]
    for p in positions:
        pnl = p.get("unrealized_pnl")
        pnl_text = f"{pnl:+.2f} $" if pnl is not None else "-"
        lines.append(
            f"{p['ticker']} {p['direction']} {p['size']:.4f} @ {p['entry_price']:.2f}\n"
            f"  stop {p.get('stop', '-')} | hedef {p.get('target', '-')} | PnL {pnl_text}\n"
            f"  NEDEN: {p.get('neden_calismali', '(gerekce yok!)')[:160]}\n"
            f"  NEDEN YANILIRIM: {p.get('neden_yanilmis_olurum', '-')[:160]}"
        )
    return "\n".join(lines)
