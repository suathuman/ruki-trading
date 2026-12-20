"""Sert limitler (Bolum 11.2) ve portfoy durumu.

Buradaki hicbir deger "oneri" degildir. Limit asilirsa islem REDDEDILIR;
"bu sefer istisna" diye bir kod yolu yoktur.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from src.config.schema import RiskConfig
from src.core.types import Direction
from src.utils.timeutils import MARKET_TZ, ensure_utc, now_utc


@dataclass
class OpenPosition:
    """Acik pozisyonun risk motorunun ilgilendigi yuzu."""

    ticker: str
    direction: Direction
    size: float
    entry_price: float
    stop_price: float
    sector: str | None
    opened_at: datetime
    margin_rate: float = 0.20

    @property
    def notional(self) -> float:
        return abs(self.size * self.entry_price)

    @property
    def margin_used(self) -> float:
        return self.notional * self.margin_rate

    @property
    def risk_at_stop(self) -> float:
        """Stop tetiklenirse kaybedilecek tutar."""
        return abs(self.entry_price - self.stop_price) * abs(self.size)


@dataclass
class PortfolioState:
    """Risk kararlarinin verildigi anlik durum.

    Bu nesne risk motorunun TEK girdi kaynagidir; motor kendi basina
    hicbir yerden veri okumaz. Boylece ayni motor backtest, paper ve
    canlida bit bit ayni davranir.
    """

    equity: float
    peak_equity: float
    positions: list[OpenPosition] = field(default_factory=list)
    realized_pnl_today: float = 0.0
    realized_pnl_week: float = 0.0
    trades_this_week: int = 0
    as_of: datetime = field(default_factory=now_utc)
    available_margin: float | None = None

    @property
    def gross_notional(self) -> float:
        return sum(p.notional for p in self.positions)

    @property
    def margin_used(self) -> float:
        return sum(p.margin_used for p in self.positions)

    @property
    def gross_leverage(self) -> float:
        """Nominal / ozkaynak. Bolum 12'nin 'kaldirac' dedigi bu."""
        return self.gross_notional / self.equity if self.equity > 0 else float("inf")

    @property
    def margin_used_pct(self) -> float:
        """Broker marji / ozkaynak. gross_leverage'dan FARKLI bir olcu."""
        return self.margin_used / self.equity if self.equity > 0 else float("inf")

    @property
    def drawdown_pct(self) -> float:
        """Tepeden dusus. Kaldirac circirinin (Bolum 12.3c) girdisi."""
        if self.peak_equity <= 0:
            return 0.0
        return max(0.0, (self.peak_equity - self.equity) / self.peak_equity)

    @property
    def open_count(self) -> int:
        return len(self.positions)

    def positions_in_sector(self, sector: str | None) -> list[OpenPosition]:
        if sector is None:
            return []
        return [p for p in self.positions if p.sector == sector]

    def has_position(self, ticker: str) -> bool:
        return any(p.ticker == ticker for p in self.positions)

    def notionals(self) -> dict[str, float]:
        return {p.ticker: p.notional for p in self.positions}

    def total_risk_at_stops(self) -> float:
        """Tum stoplar ayni anda tetiklenirse kaybedilecek toplam."""
        return sum(p.risk_at_stop for p in self.positions)


@dataclass(frozen=True)
class LimitBreach:
    """Ihlal edilen tek bir limit."""

    name: str
    limit: float
    actual: float
    message: str

    def __str__(self) -> str:
        return self.message


class LimitChecker:
    """Bolum 11.2 tablosunun kod karsiligi."""

    def __init__(self, cfg: RiskConfig) -> None:
        self.cfg = cfg

    # --- hesap seviyesi kapaklar (yeni pozisyondan bagimsiz) ---

    def account_breaches(self, state: PortfolioState) -> list[LimitBreach]:
        """Hesabin kendisi kapali mi? (gun/hafta/drawdown)"""
        out: list[LimitBreach] = []
        eq = state.equity

        daily_limit = eq * self.cfg.max_daily_loss_pct
        if -state.realized_pnl_today >= daily_limit:
            out.append(LimitBreach(
                "max_daily_loss", daily_limit, -state.realized_pnl_today,
                f"gunluk zarar {-state.realized_pnl_today:.2f} $ >= limit {daily_limit:.2f} $ — GUN KAPANDI",
            ))

        weekly_limit = eq * self.cfg.max_weekly_loss_pct
        if -state.realized_pnl_week >= weekly_limit:
            out.append(LimitBreach(
                "max_weekly_loss", weekly_limit, -state.realized_pnl_week,
                f"haftalik zarar {-state.realized_pnl_week:.2f} $ >= limit {weekly_limit:.2f} $ — "
                "HAFTA DURDU, manuel inceleme",
            ))

        if state.drawdown_pct >= self.cfg.max_drawdown_pct:
            out.append(LimitBreach(
                "max_drawdown", self.cfg.max_drawdown_pct, state.drawdown_pct,
                f"tepeden drawdown {state.drawdown_pct:.2%} >= limit {self.cfg.max_drawdown_pct:.0%} — "
                "TAM DURUS, manuel yeniden baslatma gerekli",
            ))

        if state.trades_this_week >= self.cfg.max_trades_per_week:
            out.append(LimitBreach(
                "max_trades_per_week", self.cfg.max_trades_per_week, state.trades_this_week,
                f"haftalik islem sayisi {state.trades_this_week} >= {self.cfg.max_trades_per_week} — "
                "spread kanamasi korumasi",
            ))

        return out

    # --- yeni pozisyona ozel kapaklar ---

    def position_breaches(
        self,
        state: PortfolioState,
        ticker: str,
        sector: str | None,
        risk_usd: float,
        notional: float,
        margin_required: float,
        max_leverage: float,
    ) -> list[LimitBreach]:
        out: list[LimitBreach] = []
        eq = state.equity

        risk_limit = eq * self.cfg.risk_per_trade_pct
        # Kayan nokta toleransi: 20.0000000001 $ limiti asmis sayilmaz.
        if risk_usd > risk_limit * (1 + 1e-9):
            out.append(LimitBreach(
                "risk_per_trade", risk_limit, risk_usd,
                f"islem riski {risk_usd:.2f} $ > limit {risk_limit:.2f} $",
            ))

        if state.open_count >= self.cfg.max_concurrent_positions:
            out.append(LimitBreach(
                "max_concurrent_positions", self.cfg.max_concurrent_positions, state.open_count,
                f"acik pozisyon {state.open_count} >= limit {self.cfg.max_concurrent_positions} — "
                "yeni sinyal kuyruga",
            ))

        if state.has_position(ticker):
            out.append(LimitBreach(
                "duplicate_position", 1, 2,
                f"{ticker} icin zaten acik pozisyon var — piramitleme yok",
            ))

        in_sector = len(state.positions_in_sector(sector))
        if sector is not None and in_sector >= self.cfg.max_positions_per_sector:
            out.append(LimitBreach(
                "max_positions_per_sector", self.cfg.max_positions_per_sector, in_sector,
                f"{sector} sektorunde {in_sector} pozisyon >= limit "
                f"{self.cfg.max_positions_per_sector} (Bolum 8.4: korele pozisyonlar tek islemdir)",
            ))

        # --- IKI AYRI KALDIRAC LIMITI (planda cozulen celiski) ---
        # 1) brut kaldirac: toplam nominal / ozkaynak
        projected_leverage = (state.gross_notional + notional) / eq if eq > 0 else float("inf")
        if projected_leverage > max_leverage * (1 + 1e-9):
            out.append(LimitBreach(
                "gross_leverage", max_leverage, projected_leverage,
                f"brut kaldirac {projected_leverage:.2f}x > limit {max_leverage:.2f}x",
            ))

        # 2) broker marji: enstruman marj orani uygulanmis tutar
        projected_margin_pct = (state.margin_used + margin_required) / eq if eq > 0 else float("inf")
        if projected_margin_pct > self.cfg.max_margin_used_pct * (1 + 1e-9):
            out.append(LimitBreach(
                "max_margin_used", self.cfg.max_margin_used_pct, projected_margin_pct,
                f"kullanilan marj {projected_margin_pct:.1%} > limit "
                f"{self.cfg.max_margin_used_pct:.0%} (marj tamponu korunmali)",
            ))

        return out


def week_bounds(ts: datetime) -> tuple[datetime, datetime]:
    """Borsa haftasinin ET'ye gore sinirlari (Pazartesi 00:00 - Pazar 23:59).

    Haftalik limitler UTC haftasina gore sayilirsa Pazar gecesi acilan
    Asya seansi yanlis haftaya duser.
    """
    market = ensure_utc(ts).astimezone(MARKET_TZ)
    start_local = (market - timedelta(days=market.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return ensure_utc(start_local), ensure_utc(start_local + timedelta(days=7))


def trading_day(ts: datetime) -> date:
    """Islem gunu (ET). Gunluk zarar limiti bu gune gore sayilir."""
    return ensure_utc(ts).astimezone(MARKET_TZ).date()
