"""Gerceklesen maliyet olcumu ve geri besleme (Bolum 13.4).

"Backtest'te harika gorunup canlida olen stratejilerin sebebi %90 budur."

Maliyet sadece tahmin edilmez, OLCULUR:
    her islem sonrasi: gercek_slipaj = gerceklesen_fiyat - beklenen_fiyat
    haftalik: bir stratejinin gercek slipaji modeli %50'den fazla asiyorsa
              -> agirligi otomatik duser
              -> 3 hafta ust uste asiyorsa strateji DURDURULUR
"""

from __future__ import annotations

import logging

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from src.config.schema import CostConfig
from src.core.types import Direction

log = logging.getLogger(__name__)
from src.utils.timeutils import ensure_utc, now_utc


@dataclass(frozen=True)
class SlippageObservation:
    """Tek bir dolumun olculen slipaji."""

    strategy: str
    ticker: str
    regime: str
    ts: datetime
    expected_price: float
    filled_price: float
    size: float
    direction: Direction
    modeled_cost_usd: float

    @property
    def slippage_per_share(self) -> float:
        """Aleyhimize kayma POZITIF, lehimize NEGATIF.

        Isaret onemli: long'da yuksek dolum kotu, short'ta dusuk dolum kotu.
        """
        return (self.filled_price - self.expected_price) * self.direction.sign

    @property
    def slippage_usd(self) -> float:
        return self.slippage_per_share * abs(self.size)

    @property
    def realized_cost_usd(self) -> float:
        """Modellenen maliyet + modellenmeyen ek kayma."""
        return self.modeled_cost_usd + max(0.0, self.slippage_usd)

    @property
    def ratio(self) -> float:
        if self.modeled_cost_usd <= 0:
            return float("inf") if self.realized_cost_usd > 0 else 1.0
        return self.realized_cost_usd / self.modeled_cost_usd


@dataclass
class StrategyPenalty:
    """Bir stratejinin maliyet modeli performansi ve cezasi."""

    strategy: str
    consecutive_breach_weeks: int = 0
    weight_multiplier: float = 1.0
    disabled: bool = False
    history: list[tuple[datetime, float]] = field(default_factory=list)

    def note(self, week_end: datetime, ratio: float) -> None:
        self.history.append((ensure_utc(week_end), ratio))


class RealizedCostTracker:
    """Olcum topla, haftalik yargila, agirligi geri besle."""

    def __init__(self, cfg: CostConfig, persist: bool = False) -> None:
        self.cfg = cfg
        self._observations: list[SlippageObservation] = []
        self._penalties: dict[str, StrategyPenalty] = {}
        self.persist = persist
        """Olcumler KALICI olarak yazilsin mi.

        Yalnizca canli yol True verir; backtest binlerce sanal dolum
        uretir ve onlari gercek maliyet defterine dokmek, olculen
        slipaji kirletirdi.
        """

    def record(self, obs: SlippageObservation) -> None:
        self._observations.append(obs)
        if self.persist:
            self._store(obs)

    def _store(self, obs: SlippageObservation) -> None:
        """Olcumu `costs` tablosuna yazar.

        NEDEN KRITIK (yakalanan acik, 2026-09-14):
          Olcumler YALNIZCA BELLEKTE tutuluyordu ve her yeniden
          baslatmada siliniyordu. `costs` tablosu bombostu.

          Bunun bedeli rapor degil KARAR: demo'da maliyet kapisi
          3.0'dan 0.5'e indirildi ve gerekcesi acikca yazilmisti —
          "gercek slipaj olculdukten sonra bu deger 3.0'a DONDURULUR".

          O sart, olcum kaydedilmedigi surece ASLA olusamaz. Yani
          gecici diye konan bir gevsetme kalici hale geliyordu ve
          bunu hicbir sey gostermiyordu.

        HATA YUTULUR: maliyet olcumu yazamamak islemi geri almak icin
        sebep degildir — pozisyon brokerde zaten acildi.
        """
        try:
            from src.db.models import CostRecord
            from src.db.session import session_scope

            with session_scope() as session:
                session.add(CostRecord(
                    trade_id=None,
                    recorded_at=obs.ts,
                    strategy=obs.strategy,
                    ticker=obs.ticker,
                    regime=obs.regime,
                    hour_of_day_utc=obs.ts.hour,
                    modeled_cost_usd=obs.modeled_cost_usd,
                    realized_cost_usd=obs.modeled_cost_usd + obs.slippage_usd,
                    modeled_slippage_usd=max(0.0, obs.modeled_cost_usd),
                    realized_slippage_usd=obs.slippage_usd,
                ))
        except Exception as exc:  # noqa: BLE001
            log.warning("%s slipaj olcumu kaydedilemedi: %s", obs.ticker, exc)

    @property
    def observations(self) -> list[SlippageObservation]:
        return list(self._observations)

    def penalty_for(self, strategy: str) -> StrategyPenalty:
        return self._penalties.setdefault(strategy, StrategyPenalty(strategy))

    def weight_multiplier(self, strategy: str) -> float:
        """Sinyal birlestirmede kullanilacak agirlik carpani."""
        p = self._penalties.get(strategy)
        if p is None:
            return 1.0
        return 0.0 if p.disabled else p.weight_multiplier

    def is_disabled(self, strategy: str) -> bool:
        p = self._penalties.get(strategy)
        return bool(p and p.disabled)

    def mean_ratio(self, strategy: str, since: datetime | None = None) -> float | None:
        """Bir stratejinin gerceklesen/modellenen maliyet orani."""
        obs = [
            o
            for o in self._observations
            if o.strategy == strategy and (since is None or o.ts >= ensure_utc(since))
        ]
        if not obs:
            return None
        modeled = sum(o.modeled_cost_usd for o in obs)
        realized = sum(o.realized_cost_usd for o in obs)
        if modeled <= 0:
            return None
        return realized / modeled

    def evaluate_week(
        self, week_end: datetime | None = None, min_observations: int = 3
    ) -> dict[str, StrategyPenalty]:
        """Haftalik degerlendirme (Bolum 13.4).

        Args:
            min_observations: bu sayidan az gozlemle ceza verilmez. Tek
                bir kotu dolum bir stratejiyi cezalandirmamali (Bolum 17.6
                ile ayni ruh: tek islemin etkisi sifir).
        """
        end = ensure_utc(week_end) if week_end else now_utc()
        start = end - timedelta(days=7)

        by_strategy: dict[str, list[SlippageObservation]] = {}
        for o in self._observations:
            if start <= o.ts <= end:
                by_strategy.setdefault(o.strategy, []).append(o)

        for strategy, obs in by_strategy.items():
            p = self.penalty_for(strategy)
            if len(obs) < min_observations:
                continue

            modeled = sum(o.modeled_cost_usd for o in obs)
            realized = sum(o.realized_cost_usd for o in obs)
            ratio = (realized / modeled) if modeled > 0 else float("inf")
            p.note(end, ratio)

            if ratio > self.cfg.strategy_penalty_threshold:
                p.consecutive_breach_weeks += 1
                # Her ihlal haftasinda agirlik yariya iner.
                p.weight_multiplier = max(0.0, p.weight_multiplier * 0.5)
                if p.consecutive_breach_weeks >= self.cfg.penalty_weeks_to_disable:
                    p.disabled = True
                    p.weight_multiplier = 0.0
            else:
                # Toparlanma yavas: bir iyi hafta cezayi tamamen silmez.
                p.consecutive_breach_weeks = 0
                if not p.disabled:
                    p.weight_multiplier = min(1.0, p.weight_multiplier * 1.5 if p.weight_multiplier > 0 else 0.25)

        return dict(self._penalties)

    def report(self) -> str:
        if not self._penalties:
            return "maliyet modeli sapmasi: kayit yok"
        lines = []
        for name, p in sorted(self._penalties.items()):
            state = "DURDURULDU" if p.disabled else f"agirlik x{p.weight_multiplier:.2f}"
            last = f"{p.history[-1][1]:.2f}x" if p.history else "-"
            lines.append(f"  {name:18s} son oran {last:>6s}  ihlal haftasi {p.consecutive_breach_weeks}  {state}")
        return "maliyet modeli sapmasi:\n" + "\n".join(lines)
