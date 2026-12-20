"""Sinyal birlestirme (Bolum 10).

    sinyal_skoru = Σ(strateji_agirligi x strateji_guveni)
                 x rejim_uygunluk_carpani
                 x likidite_carpani

    Esik: skor >= 0.65

Bolum 10.1 — ABSTENTION: sistemin en degerli ciktisi cogu zaman
"karar veremiyorum"dur. Hedef 300 sembolden gunde 0-2 sinyal. SIFIR
sinyal gunu normal ve iyidir. Bu yuzden bu modul varsayilan olarak
HAYIR der; evet demek icin kanit gerekir.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import cast

from src.config.schema import Regime
from src.core.types import Direction, MarketContext, Rationale, Signal

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AggregatedSignal:
    """Birden fazla stratejinin uzerinde anlastigi aday."""

    signal: Signal
    score: float
    contributors: list[str]
    strategy_versions: dict[str, str]
    components: dict = field(default_factory=dict)

    @property
    def is_confluent(self) -> bool:
        return len(self.contributors) > 1


@dataclass(frozen=True)
class Abstention:
    """Karar verilmedigi durum. Bu da bir CIKTIDIR, hata degil."""

    ticker: str
    reason: str
    best_score: float = 0.0
    candidates: int = 0


def regime_fit_multiplier(
    signals: list[Signal],
    regime: Regime,
    strategy_regimes: dict[str, set] | None = None,
) -> float:
    """Rejim uygunluk carpani.

    Carpan REJIM GUVENILIRLIGINI yansitir: kriz rejiminde hicbir sinyal
    gecmez, yuksek volatilitede skor kirpilir.

    BEYAN EDILEN REJIM KIRPILMAZ — cifte cezalandirmayi onler:

      Kirpma "bu strateji bu rejim icin tasarlanmadi, guvenini azalt"
      demektir. Ama strateji `active_regimes()` icinde o rejimi ZATEN
      BEYAN ediyorsa, tam da orada calismak uzere tasarlanmistir ve
      kirpmak beyani cezalandirmak olur.

      earnings_drift bunu canlida yasadi: PEAD tanimi geregi kazanc
      aciklamasi SONRASI hisselerde calisir, onlar high_vol'dur ve
      strateji high_vol'u active_regimes()'inde beyan eder. Yine de
      0.7 ile kirpiliyordu; tavani 0.60'tan 0.42'ye dusuyor ve esigi
      hicbir kosulda gecemiyordu. 295 ham sinyal, sifir islem.

    Muafiyet yalnizca KATKI VEREN TUM stratejiler rejimi beyan
    ediyorsa uygulanir: biri icin tasarlanmamis bir rejimde, ortak
    skoru tam agirlikla gecirmek diger katilimcinin belirsizligini
    gormezden gelmek olurdu.

    CRISIS KOSULSUZ sifirdir. Orada "bu strateji kriz icin tasarlandi"
    diye bir muafiyet yoktur: krizde her sey ayni yone gider ve tekil
    sinyallerin bilgi degeri kalmaz (Bolum 10).
    """
    if regime is Regime.CRISIS:
        return 0.0
    if regime is not Regime.HIGH_VOL:
        return 1.0

    declared = strategy_regimes or {}
    if signals and all(regime in declared.get(s.strategy, set()) for s in signals):
        return 1.0
    return 0.7


def _regime_multipliers(active_regimes: set | None = None) -> dict[Regime, float]:
    """Bir stratejiye UYGULANACAK rejim carpanlari.

    Degerler `regime_fit_multiplier`in KENDISINDEN turetilir, elle
    yazilmaz: sessizlik kontrolunun carpanlari kendi kopyasinda
    tutmasi, tam olarak yakalamasi gereken hatanin ta kendisi olurdu —
    carpan degistiginde kontrol eski degerle dogrulamaya devam ederdi.

    `active_regimes` verilirse muafiyet de hesaba katilir; verilmezse
    strateji hicbir rejim beyan etmemis gibi (en kotu durum) davranir.
    """
    probe = cast("list[Signal]", [_RegimeProbe()])
    declared = {_RegimeProbe.strategy: set(active_regimes or set())}
    return {
        regime: regime_fit_multiplier(probe, regime, declared)
        for regime in Regime
    }


class _RegimeProbe:
    """Carpan sorgusu icin sahte sinyal — yalnizca `strategy` alani okunur."""

    strategy = "__probe__"


@dataclass(frozen=True)
class MuteVerdict:
    """Bir stratejinin hangi rejimlerde esigi gecemedigi.

    `is_total` ayrimi onemli: her rejimde sessiz olan strateji hicbir
    kosulda islem actiramaz, bazi rejimlerde sessiz olan ise yalnizca
    o rejimlerde kordur — ve strateji tam da o rejimde calisiyorsa
    (kazanc suruklemesi ve high_vol gibi) pratikte ikisi ayni sonucu
    verir.
    """

    strategy: str
    base_reachable: float
    best_reachable: float
    worst_reachable: float
    silent_regimes: list[Regime]
    total_regimes: int
    threshold: float

    @property
    def is_total(self) -> bool:
        return len(self.silent_regimes) == self.total_regimes

    def __str__(self) -> str:
        regimes = ", ".join(r.value for r in self.silent_regimes)
        if self.is_total:
            return (
                f"{self.strategy} (ulasilabilir maks skor {self.best_reachable:.2f} "
                f"< esik {self.threshold:.2f}; her rejimde sessiz)"
            )
        return (
            f"{self.strategy} ({regimes} rejiminde maks skor "
            f"{self.worst_reachable:.2f} < esik {self.threshold:.2f}; "
            f"ham tavan {self.base_reachable:.2f})"
        )


def liquidity_multiplier(ctx: MarketContext, max_spread_multiple: float = 3.0) -> float:
    """Likidite carpani.

    Spread asil dusmandir (Bolum 3.3). Genis spread skoru dogrudan
    dusurur; normalin `max_spread_multiple` kati ustunde sifirlar.
    """
    spread_ratio = ctx.extras.get("spread_ratio")
    rel_vol = ctx.feature("rel_volume")

    mult = 1.0
    if spread_ratio is not None:
        if spread_ratio >= max_spread_multiple:
            return 0.0
        mult *= max(0.0, 1.0 - 0.3 * (spread_ratio - 1.0))
    if rel_vol is not None and rel_vol < 0.5:
        # Ortalamanin yarisindan az hacim: cikista dolum bulunamayabilir.
        mult *= 0.6
    return max(0.0, min(1.0, mult))


class SignalAggregator:
    """Strateji ciktilarini tek bir karara indirger."""

    def __init__(
        self,
        threshold: float,
        strategy_weights: dict[str, float],
        strategy_regimes: dict[str, set] | None = None,
    ) -> None:
        self.threshold = threshold
        self.weights = strategy_weights
        # Strateji adi -> `active_regimes()`. Rejim kirpmasinin cifte
        # cezaya donusmemesi icin gerekli (bkz. regime_fit_multiplier).
        # Verilmezse hicbir muafiyet uygulanmaz: bilinmeyen durumda
        # KIRPMAK, kirpmamaktan guvenlidir.
        self.strategy_regimes = strategy_regimes or {}

    def structurally_mute(self, strategy_max_confidence: dict[str, float]) -> dict[str, MuteVerdict]:
        """Esigi TEK BASINA gecmesi matematiksel olarak imkansiz stratejiler.

        Neden gerekli: skor = agirlik x guven oldugundan, bir stratejinin
        agirligi ile ulasabilecegi maksimum guvenin carpimi esigin altinda
        kaliyorsa o strateji tek basina ASLA islem actiramaz. Yalnizca
        baska bir strateji ile ayni anda tetiklendiginde gorunur olur.

        Bu sessiz bir arizadir: strateji "acik" gorunur, backtest kosar,
        hicbir hata vermez ve hic sinyal uretmez. Backtest'te bu durumu
        "strateji kotu" diye yorumlamak, aslinda hic denenmemis bir
        stratejiyi mahkum etmek olur.

        CARPANLAR HESABA KATILIR — kontrolun eski hali `agirlik x guven`e
        bakiyordu, oysa esikle kiyaslanan deger `aggregate()` icinde
        REJIM ve LIKIDITE carpanlariyla kirpilmis skordur. Fark sessizdi
        ve gercek bir olayda ortaya cikti:

            earnings_drift guven tavani 0.60, agirlik 1.0, esik 0.50.
            Kontrol "0.60 >= 0.50, sorun yok" diyordu. Ama strateji
            yapisi geregi kazanc aciklamasi SONRASI hisselerde calisir
            ve bunlar high_vol rejimindedir; orada carpan 0.7, yani
            ulasilabilir tavan 0.42 < 0.50. Strateji canlida 295 ham
            sinyal uretti, HICBIRI esigi gecmedi.

        Rejim carpanlari `regime_fit_multiplier`in KENDISINDEN turetilir,
        buraya sabit yazilmaz: beyan ile formulun ayrisabildigi her yer
        tam olarak bu hatanin uredigi yerdir.

        CRISIS (carpan 0.0) haric tutulur — orada yeni pozisyon acilmamasi
        kasitli bir karardir, sessiz ariza degil. Likidite carpani da
        haric: baglama gore degisir, statik olarak bilinemez. Yani burasi
        IYIMSER bir tahmindir; "sessiz" dedigi strateji kesinlikle
        sessizdir, "sessiz degil" dedigi ise ancak likidite normalken
        sinyal uretebilir.

        MUAFIYET DE HESABA KATILIR: strateji bir rejimi beyan ediyorsa
        orada kirpilmaz, dolayisiyla ulasabildigi skor daha yuksektir.
        Bunu atlamak kontrolu bu kez TERS yonde yaniltirdi — sessiz
        olmayan bir stratejiyi sessiz diye raporlardi ve uyari kisa
        surede gormezden gelinen bir gurultuye donerdi.

        Args:
            strategy_max_confidence: strateji adi -> ulasabilecegi maksimum
                guven skoru (strateji sinifindan okunur).

        Returns:
            Her rejimde ya da yalnizca bazi rejimlerde sessiz kalan
            stratejiler.
        """
        verdicts: dict[str, MuteVerdict] = {}
        for name, max_conf in strategy_max_confidence.items():
            multipliers = _regime_multipliers(self.strategy_regimes.get(name))
            # CRISIS kasitli sifir; sessizlik analizine girmez.
            active = {r: m for r, m in multipliers.items() if m > 0.0}

            base = self.weights.get(name, 0.0) * max_conf
            silent = sorted(
                (r for r, m in active.items() if base * m < self.threshold),
                key=lambda r: r.value,
            )
            if not silent:
                continue
            verdicts[name] = MuteVerdict(
                strategy=name,
                base_reachable=round(base, 4),
                best_reachable=round(base * max(active.values()), 4),
                worst_reachable=round(base * min(active.values()), 4),
                silent_regimes=silent,
                total_regimes=len(active),
                threshold=self.threshold,
            )
        return verdicts

    def assert_no_mute_strategies(self, strategy_max_confidence: dict[str, float]) -> None:
        """Sessiz strateji varsa GURULTULU sekilde uyarir.

        TAM sessizlik (her rejimde) ile KISMI sessizlik (bazi rejimlerde)
        ayri raporlanir: ikisi de gercek bir ariza ama aciliyetleri
        farklidir ve tek satirda birlestirilirse kismi olan tam olanin
        golgesinde kaybolur.
        """
        verdicts = self.structurally_mute(strategy_max_confidence)
        if not verdicts:
            return

        total = [v for v in verdicts.values() if v.is_total]
        partial = [v for v in verdicts.values() if not v.is_total]

        if total:
            log.critical(
                "YAPISAL OLARAK SESSIZ STRATEJI: %s. Bu stratejiler tek baslarina asla "
                "sinyal uretemez; agirliklari veya guven tavanlari duzeltilmeli.",
                ", ".join(str(v) for v in total),
            )
        if partial:
            log.critical(
                "REJIME BAGLI SESSIZ STRATEJI: %s. Bu stratejiler bazi rejimlerde tek "
                "baslarina sinyal uretemez; stratejinin calistigi rejim bunlardan biriyse "
                "canlida hic islem acmaz.",
                ", ".join(str(v) for v in partial),
            )

    def aggregate(
        self, ctx: MarketContext, signals: list[Signal], max_spread_multiple: float = 3.0
    ) -> AggregatedSignal | Abstention:
        """Sinyalleri birlestir; esigi gecemezse cekimser kal."""
        if not signals:
            return Abstention(ctx.ticker, "hicbir strateji sinyal uretmedi")

        # Zit yonlu sinyaller = stratejiler anlasamiyor = karar verme.
        directions = {s.direction for s in signals}
        if len(directions) > 1:
            return Abstention(
                ctx.ticker,
                f"stratejiler zit yonde ({', '.join(sorted(d.value for d in directions))})",
                candidates=len(signals),
            )

        # Bolum 10 formulu, birebir:
        #   sinyal_skoru = Σ (strateji_agirligi x strateji_guveni)
        #                x rejim_uygunluk_carpani x likidite_carpani
        #
        # TOPLAM kullanilir, ortalama DEGIL. Ortalama alsaydik iki bagimsiz
        # stratejinin ayni yonu gostermesi skoru hic artirmazdi; oysa
        # konsensus gercek bir bilgidir. Toplam, uzlasmayi dogal olarak
        # odullendirir ve ayri bir "prim" terimine gerek birakmaz.
        base = sum(self.weights.get(s.strategy, 0.0) * s.confidence for s in signals)

        regime_mult = regime_fit_multiplier(signals, ctx.regime, self.strategy_regimes)
        liq_mult = liquidity_multiplier(ctx, max_spread_multiple)
        score = base * regime_mult * liq_mult

        if regime_mult == 0.0:
            return Abstention(ctx.ticker, f"rejim {ctx.regime.value}: yeni pozisyon yok", score, len(signals))
        if liq_mult == 0.0:
            return Abstention(ctx.ticker, "likidite/spread kabul edilemez", score, len(signals))
        if score < self.threshold:
            return Abstention(
                ctx.ticker,
                f"skor {score:.3f} < esik {self.threshold:.2f} — karar veremiyorum",
                score,
                len(signals),
            )

        primary = max(signals, key=lambda s: self.weights.get(s.strategy, 0.0) * s.confidence)
        merged = self._merge(primary, signals, score)
        return AggregatedSignal(
            signal=merged,
            score=round(score, 4),
            contributors=[s.strategy for s in signals],
            strategy_versions={s.strategy: s.strategy_version for s in signals},
            components={
                "base": round(base, 4),
                "regime_multiplier": regime_mult,
                "liquidity_multiplier": round(liq_mult, 4),
            },
        )

    def _merge(self, primary: Signal, signals: list[Signal], score: float) -> Signal:
        """Birden fazla sinyali tek bir emre indirger.

        Stop: EN SIKI olan secilir (en muhafazakar).
        Hedef: EN YAKIN olan secilir (en muhafazakar).
        Ikisi de kasitli: birlestirme risk artirmaz, azaltir.
        """
        if len(signals) == 1:
            return primary

        direction = primary.direction
        if direction is Direction.LONG:
            stop = max(s.stop_price for s in signals)
            target = min(s.target_price for s in signals)
        else:
            stop = min(s.stop_price for s in signals)
            target = max(s.target_price for s in signals)

        # Muhafazakar birlestirme hedefi girisin yanlis tarafina getirdiyse
        # birincil sinyalin kendi hedefine don.
        if (direction is Direction.LONG and target <= primary.entry_price) or (
            direction is Direction.SHORT and target >= primary.entry_price
        ):
            target = primary.target_price

        why = " | ".join(f"[{s.strategy}] {s.rationale.neden_calismali}" for s in signals)
        why_not = " | ".join(f"[{s.strategy}] {s.rationale.neden_yanilmis_olurum}" for s in signals)

        return Signal(
            ticker=primary.ticker,
            direction=direction,
            entry_price=primary.entry_price,
            stop_price=stop,
            target_price=target,
            confidence=round(min(0.9, score), 4),
            strategy="+".join(sorted(s.strategy for s in signals)),
            strategy_version=";".join(f"{s.strategy}={s.strategy_version}" for s in sorted(signals, key=lambda x: x.strategy)),
            rationale=Rationale(neden_calismali=why, neden_yanilmis_olurum=why_not),
            ts=primary.ts,
            regime=primary.regime,
            features={**{k: v for s in signals for k, v in s.features.items()}, "aggregate_score": score},
        )
