"""Detektor uretimi (Bolum 16.2 adim 4).

  "Her hipotez icin otomatik Python detektor fonksiyonu"

GUVENLIK KARARI — KEYFI KOD URETILMEZ:
  Spesifikasyon "hipotez -> Python detektor" diyor. Naif okuma, metinden
  Python kaynak kodu uretip `exec` etmektir. Bunu YAPMIYORUZ. Sebebi
  yalnizca guvenlik degil, DOGRULANABILIRLIK:

    - Uretilen kodun ne yaptigi denetlenemez; backtest sonucuna
      guvenilemez.
    - Bir kaynak metni degistiginde detektorun davranisi ongorulemez
      bicimde degisir.
    - `exec` ile calisan kod, look-ahead bias'i sessizce iceri sokabilir
      (ornegin gelecek mumu okuyarak) ve bunu kimse fark etmez.

  Bunun yerine SINIRLI BIR DSL kullanilir: hipotez, onceden tanimli ve
  test edilmis yapi taslarindan (predicate) olusan bir agaca cevrilir.
  Her yapi tasi `decision_frame` uzerinde calisir — yani look-ahead
  yapisal olarak imkansizdir.

  Ifade edilemeyen hipotez, DETEKTORU URETILMEZ ve "ifade edilemedi"
  gerekcesiyle reddedilenler arsivine yazilir. Yanlis bir detektorle
  test etmektense hic test etmemek dogrudur.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field

import pandas as pd

from src.learn.dedupe import CanonicalHypothesis

log = logging.getLogger(__name__)

# Detektorlerin okuyabilecegi TEK veri kaynagi: karar cercevesi sutunlari.
# Bu liste bir izin listesidir; disindaki hicbir sutuna erisilemez.
ALLOWED_FEATURES = {
    "ema_9", "ema_21", "ema_50", "ema_200",
    "rsi_14", "atr_14", "atr_pct", "atr_percentile",
    "bb_mid", "bb_upper", "bb_lower", "bb_width",
    "adx", "plus_di", "minus_di",
    "dc_upper", "dc_lower",
    "rel_volume", "vwap", "obv",
    "ret_1", "ret_5", "ret_20", "realized_vol_20",
    "prev_open", "prev_high", "prev_low", "prev_close", "prev_volume",
}

Predicate = Callable[[pd.Series], bool]


@dataclass(frozen=True)
class Condition:
    """Tek bir test edilebilir kosul."""

    name: str
    description: str
    predicate: Predicate
    required_features: set[str] = field(default_factory=set)

    def evaluate(self, row: pd.Series) -> bool:
        for feature in self.required_features:
            if feature not in row.index or pd.isna(row[feature]):
                return False
        try:
            return bool(self.predicate(row))
        except Exception:  # noqa: BLE001 — bozuk kosul sinyal uretmez
            return False


def _f(row: pd.Series, name: str) -> float:
    return float(row[name])


# ---------------------------------------------------------------------------
# Yapi taslari — hepsi elle yazilmis, test edilmis, look-ahead'siz
# ---------------------------------------------------------------------------

CONDITION_LIBRARY: dict[str, Condition] = {
    "trend_up": Condition(
        "trend_up", "EMA 21 > EMA 50 (yukselen trend)",
        lambda r: _f(r, "ema_21") > _f(r, "ema_50"), {"ema_21", "ema_50"},
    ),
    "trend_down": Condition(
        "trend_down", "EMA 21 < EMA 50 (alcalan trend)",
        lambda r: _f(r, "ema_21") < _f(r, "ema_50"), {"ema_21", "ema_50"},
    ),
    "above_ema200": Condition(
        "above_ema200", "fiyat 200 EMA ustunde",
        lambda r: _f(r, "prev_close") > _f(r, "ema_200"), {"prev_close", "ema_200"},
    ),
    "strong_trend": Condition(
        "strong_trend", "ADX > 25",
        lambda r: _f(r, "adx") > 25.0, {"adx"},
    ),
    "weak_trend": Condition(
        "weak_trend", "ADX < 20 (yatay)",
        lambda r: _f(r, "adx") < 20.0, {"adx"},
    ),
    "oversold": Condition(
        "oversold", "RSI < 30",
        lambda r: _f(r, "rsi_14") < 30.0, {"rsi_14"},
    ),
    "overbought": Condition(
        "overbought", "RSI > 70",
        lambda r: _f(r, "rsi_14") > 70.0, {"rsi_14"},
    ),
    "volume_surge": Condition(
        "volume_surge", "hacim 20g ortalamasinin 2 kati",
        lambda r: _f(r, "rel_volume") >= 2.0, {"rel_volume"},
    ),
    "volume_confirm": Condition(
        "volume_confirm", "hacim ortalamanin 1.5 kati",
        lambda r: _f(r, "rel_volume") >= 1.5, {"rel_volume"},
    ),
    "volume_dry_up": Condition(
        "volume_dry_up", "hacim ortalamanin altinda (sikisma)",
        lambda r: _f(r, "rel_volume") < 0.8, {"rel_volume"},
    ),
    "breakout_up": Condition(
        "breakout_up", "fiyat 20 gunluk tepeyi kirdi",
        lambda r: _f(r, "prev_close") > _f(r, "dc_upper"), {"prev_close", "dc_upper"},
    ),
    "breakout_down": Condition(
        "breakout_down", "fiyat 20 gunluk dibi kirdi",
        lambda r: _f(r, "prev_close") < _f(r, "dc_lower"), {"prev_close", "dc_lower"},
    ),
    "below_lower_band": Condition(
        "below_lower_band", "fiyat Bollinger alt bandinda",
        lambda r: _f(r, "prev_close") <= _f(r, "bb_lower"), {"prev_close", "bb_lower"},
    ),
    "above_upper_band": Condition(
        "above_upper_band", "fiyat Bollinger ust bandinda",
        lambda r: _f(r, "prev_close") >= _f(r, "bb_upper"), {"prev_close", "bb_upper"},
    ),
    "squeeze": Condition(
        "squeeze", "Bollinger bantlari daralmis",
        lambda r: _f(r, "bb_width") < 0.04, {"bb_width"},
    ),
    "momentum_positive": Condition(
        "momentum_positive", "20 gunluk getiri pozitif",
        lambda r: _f(r, "ret_20") > 0.0, {"ret_20"},
    ),
    "momentum_strong": Condition(
        "momentum_strong", "20 gunluk getiri > %5",
        lambda r: _f(r, "ret_20") > 0.05, {"ret_20"},
    ),
    "low_volatility": Condition(
        "low_volatility", "ATR yuzdeligi < 0.4",
        lambda r: _f(r, "atr_percentile") < 0.4, {"atr_percentile"},
    ),
    "high_volatility": Condition(
        "high_volatility", "ATR yuzdeligi > 0.8",
        lambda r: _f(r, "atr_percentile") > 0.8, {"atr_percentile"},
    ),
    "above_vwap": Condition(
        "above_vwap", "fiyat VWAP ustunde",
        lambda r: _f(r, "prev_close") > _f(r, "vwap"), {"prev_close", "vwap"},
    ),
}

# Hipotez metnindeki kaliplar -> yapi taslari.
KEYWORD_TO_CONDITIONS: list[tuple[re.Pattern, list[str]]] = [
    (re.compile(r"\bboga bayragi\b|\bbull flag\b", re.I), ["momentum_strong", "volume_dry_up", "trend_up"]),
    (re.compile(r"\bayi bayragi\b|\bbear flag\b", re.I), ["trend_down", "volume_dry_up"]),
    (re.compile(r"\bkirilim\b|\bbreakout\b", re.I), ["breakout_up", "volume_confirm"]),
    (re.compile(r"\bgeri cekilme\b|\bpullback\b", re.I), ["trend_up", "oversold"]),
    (re.compile(r"\bortalamaya donus\b|\bmean reversion\b", re.I), ["weak_trend", "oversold", "below_lower_band"]),
    (re.compile(r"\basiri satim\b|\boversold\b", re.I), ["oversold"]),
    (re.compile(r"\basiri alim\b|\boverbought\b", re.I), ["overbought"]),
    (re.compile(r"\bmomentum\b|\bgoreli guc\b", re.I), ["momentum_strong", "trend_up"]),
    (re.compile(r"\baltin kesisim\b|\bgolden cross\b", re.I), ["trend_up", "above_ema200"]),
    (re.compile(r"\bolum kesisimi\b|\bdeath cross\b", re.I), ["trend_down"]),
    (re.compile(r"\bsikisma\b|\bsqueeze\b|\bdaralma\b", re.I), ["squeeze", "low_volatility"]),
    (re.compile(r"\bhacim\b|\bvolume\b", re.I), ["volume_confirm"]),
    (re.compile(r"\bvwap\b", re.I), ["above_vwap"]),
    (re.compile(r"\bhareketli ortalama\b|\bmoving average\b|\bema\b|\bsma\b", re.I), ["trend_up"]),
    (re.compile(r"\bucgen\b|\btriangle\b", re.I), ["squeeze", "volume_confirm"]),
    (re.compile(r"\btrend\b", re.I), ["strong_trend"]),
]


@dataclass
class Detector:
    """Bir hipotezin calistirilabilir hali.

    Ozellikle bir SINIF degil, veri + davranis: uretilen kod yok,
    yalnizca kutuphanedeki yapi taslarina referanslar var.
    """

    name: str
    canonical_key: str
    conditions: list[Condition]
    direction: str = "long"
    timeframe: str = "1d"
    source_spec: dict = field(default_factory=dict)

    @property
    def required_features(self) -> set[str]:
        out: set[str] = set()
        for c in self.conditions:
            out |= c.required_features
        return out

    def matches(self, row: pd.Series) -> bool:
        """TUM kosullar saglaniyor mu (mantiksal VE)."""
        return all(c.evaluate(row) for c in self.conditions)

    def scan(self, decision: pd.DataFrame) -> pd.Series:
        """Karar cercevesi uzerinde tetiklenme maskesi.

        `decision` HER ZAMAN shift(1) uygulanmis karar cercevesidir;
        detektorler ham mumlari goremez, dolayisiyla look-ahead
        yapamazlar.
        """
        if decision.empty:
            return pd.Series(dtype=bool)
        return decision.apply(self.matches, axis=1)

    def describe(self) -> str:
        return f"{self.name} [{self.direction}] = " + " VE ".join(c.description for c in self.conditions)


class DetectorGenerationError(RuntimeError):
    """Hipotez sinirli DSL ile ifade edilemedi."""


def generate_detector(hypothesis: CanonicalHypothesis, min_conditions: int = 2) -> Detector:
    """Kanonik hipotezden detektor uretir.

    Raises:
        DetectorGenerationError: hipotez yapi taslariyla ifade
            edilemiyorsa. Bu bir BASARISIZLIK DEGIL, dogru davranistir:
            ifade edilemeyen hipotezi tahminle test etmek, yanlis bir
            sonucu dogru sanmaktan daha kotudur.
    """
    spec = hypothesis.primary
    text = f"{hypothesis.isim} {spec.giris} {spec.cikis}"

    names: list[str] = []
    for pattern, condition_names in KEYWORD_TO_CONDITIONS:
        if pattern.search(text):
            for n in condition_names:
                if n not in names:
                    names.append(n)

    # Celisen kosullari ele (ayni anda hem yukselen hem alcalan trend olamaz).
    conflicts = [("trend_up", "trend_down"), ("oversold", "overbought"),
                 ("breakout_up", "breakout_down"), ("low_volatility", "high_volatility"),
                 ("volume_surge", "volume_dry_up"), ("strong_trend", "weak_trend")]
    for a, b in conflicts:
        if a in names and b in names:
            # Celisen ciftte kutuphane sirasina gore ilk ad (a) kalir, ikincisi (b) atilir;
            # metindeki gecis sirasi dikkate ALINMAZ.
            names = [n for n in names if n != b]

    if len(names) < min_conditions:
        raise DetectorGenerationError(
            f"{hypothesis.isim}: sinirli DSL ile ifade edilemedi "
            f"({len(names)} kosul, minimum {min_conditions}). "
            "Detektor URETILMEDI — tahminle test edilmez."
        )

    direction = "short" if any(n in names for n in ("trend_down", "breakout_down", "overbought")) else "long"

    return Detector(
        name=hypothesis.isim,
        canonical_key=hypothesis.canonical_key,
        conditions=[CONDITION_LIBRARY[n] for n in names],
        direction=direction,
        timeframe=spec.zaman_dilimi,
        source_spec=spec.as_dict(),
    )


def generate_all(
    hypotheses: list[CanonicalHypothesis],
) -> tuple[list[Detector], list[tuple[CanonicalHypothesis, str]]]:
    """Toplu detektor uretimi.

    Returns:
        (uretilen detektorler, (hipotez, red_sebebi) ciftleri)
    """
    detectors: list[Detector] = []
    failed: list[tuple[CanonicalHypothesis, str]] = []
    for hypothesis in hypotheses:
        try:
            detectors.append(generate_detector(hypothesis))
        except DetectorGenerationError as exc:
            failed.append((hypothesis, str(exc)))
            log.info("detektor uretilemedi: %s", exc)
    return detectors, failed
