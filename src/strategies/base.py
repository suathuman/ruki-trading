"""Strateji arayuzu (Bolum 9.3).

KRITIK SOZLESME: ayni `evaluate()` kodu hem backtest, hem paper, hem
canlida calisir. Ayri kod yazilirsa backtest yalan soyler.

Bunu mumkun kilan sey `evaluate`in SAF olmasidir: girdisi yalnizca
`MarketContext`, ciktisi `Signal | None`, yan etkisi yok. Saf olmayan
bir strateji (DB'ye yazan, saati okuyan, ag cagiran) backtest'te farkli
davranir ve fark fark edilmez.
"""

from __future__ import annotations

import logging

from abc import ABC, abstractmethod
from dataclasses import dataclass

from src.config.schema import Regime
from src.core.types import MarketContext, Signal

# Bolum 15.2 overfit korumasi: strateji basina en fazla 5 parametre.
MAX_STRATEGY_PARAMS = 5


@dataclass(frozen=True)
class StrategyParams:
    """Parametre tabani. Alt siniflar alan ekler; sayilari denetlenir."""

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}


class Strategy(ABC):
    """Tum stratejilerin tabani."""

    name: str = "base"

    def __init__(self, params: StrategyParams | None = None) -> None:
        self.params = params or StrategyParams()
        count = len(self.params.as_dict())
        if count > MAX_STRATEGY_PARAMS:
            # Bolum 15.2: parametre sayisi arttikca overfit kacinilmaz olur.
            raise ValueError(
                f"{self.name}: {count} parametre, ust sinir {MAX_STRATEGY_PARAMS} "
                "(Bolum 15.2 overfit korumasi)"
            )

    @abstractmethod
    def evaluate(self, ctx: MarketContext) -> Signal | None:
        """Sinyal uret veya None.

        SAF FONKSIYON: yan etkisi olmamali, disaridan veri okumamali,
        `ctx` disinda hicbir sey gormemeli.
        """

    @abstractmethod
    def active_regimes(self) -> set[Regime]:
        """Bu strateji hangi rejimlerde calisir (Bolum 8.3, 17.8)."""

    @abstractmethod
    def version(self) -> str:
        """Semantik surum. Her sinyalin hangi surumden geldigi loglanir."""

    def max_confidence(self) -> float:
        """Ulasabilecegi en yuksek guven skoru (yapisal sessizlik tespiti icin)."""
        return 1.0

    # ---- ortak yardimcilar ----

    def is_active_in(self, regime: Regime) -> bool:
        return regime in self.active_regimes()

    def _atr_stop(self, ctx: MarketContext, entry: float, direction_sign: int, multiple: float) -> float | None:
        """ATR bazli stop. Sabit yuzde stop KULLANILMAZ (Bolum 11.1):
        her hissenin volatilitesi farklidir."""
        atr = ctx.feature("atr_14")
        if atr is None or atr <= 0:
            return None
        return entry - direction_sign * multiple * atr

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(v{self.version()})"


log = logging.getLogger(__name__)


class StrategyRegistry:
    """Ad -> strateji ornegi. Config'teki `strategies` blogu buradan cozulur."""

    def __init__(self) -> None:
        self._strategies: dict[str, Strategy] = {}

    def register(self, strategy: Strategy) -> None:
        if strategy.name in self._strategies:
            raise ValueError(f"strateji zaten kayitli: {strategy.name}")
        self._strategies[strategy.name] = strategy

    def get(self, name: str) -> Strategy | None:
        return self._strategies.get(name)

    def enabled(self, config_strategies: dict) -> list[Strategy]:
        """Config'te acik olan ve kayitli olan stratejiler."""
        out = []
        for name, entry in config_strategies.items():
            if not getattr(entry, "enabled", False):
                continue
            strat = self._strategies.get(name)
            if strat is None:
                raise ValueError(f"config'te acik ama kayitli olmayan strateji: {name}")

            overrides = dict(getattr(entry, "params", {}) or {})
            if overrides:
                strat = self._with_params(strat, name, overrides)
            out.append(strat)
        return out

    @staticmethod
    def _with_params(strategy: Strategy, name: str, overrides: dict) -> Strategy:
        """Config'ten gelen parametrelerle YENI bir strateji nesnesi.

        Kayittaki nesne DEGISTIRILMEZ: ayni kayit birden fazla ortamda
        kullanilabilir ve birinin ayari digerine sizmamalidir.

        Bilinmeyen parametre adi SESSIZCE YUTULMAZ — yazim hatasi,
        "ayari degistirdim ama hicbir sey olmadi" seklinde ortaya
        cikardi ve bulunmasi zor olurdu.
        """
        import dataclasses

        params = strategy.params
        known = {f.name for f in dataclasses.fields(params)}
        unknown = set(overrides) - known
        if unknown:
            raise ValueError(
                f"{name} icin bilinmeyen parametre(ler): {sorted(unknown)}. "
                f"Gecerli olanlar: {sorted(known)}"
            )

        updated = dataclasses.replace(params, **overrides)
        clone = type(strategy)(updated)
        log.info("%s parametreleri config'ten gecersiz kilindi: %s", name, overrides)
        return clone

    def all(self) -> list[Strategy]:
        return list(self._strategies.values())

    def __contains__(self, name: str) -> bool:
        return name in self._strategies


def build_default_registry() -> StrategyRegistry:
    """Varsayilan strateji kaydi (dairesel import icin gec yukleme)."""
    from src.strategies.core_portfolio import CorePortfolio
    from src.strategies.earnings_drift import EarningsDrift
    from src.strategies.earnings_miss import EarningsMiss
    from src.strategies.insider_cluster import InsiderCluster
    from src.strategies.mean_reversion import MeanReversion
    from src.strategies.momentum_rank import MomentumRank
    from src.strategies.news_reaction import NewsReaction
    from src.strategies.trend_breakout import TrendBreakout

    registry = StrategyRegistry()
    for strat in (
        TrendBreakout(), MeanReversion(), MomentumRank(), NewsReaction(),
        CorePortfolio(), EarningsDrift(), EarningsMiss(), InsiderCluster(),
    ):
        registry.register(strat)
    return registry
