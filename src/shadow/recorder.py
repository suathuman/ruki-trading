"""Shadow mode — sinyalleri KAYDEDER, islem YAPMAZ (Bolum 16.2 adim 7).

NEDEN VAR:
  `earnings_drift` dort kapidan ucunu gecti ama COKLU TEST duzeltmesinde
  kaldi (p 0.033 -> Bonferroni 0.82). Bu dogru bir sonuc: bu oturumda
  25+ hipotez denendi ve duzeltme aramayi cezalandirir (Bolum 16.3).

  Bir Bonferroni cezasi "daha iyi istatistik" ile asilamaz — cunku ceza
  ISTATISTIKTEN degil, ARAMADAN kaynaklanir. Tek mesru cozum ARANMAMIS
  VERIDIR: bugunden ileriye dogru biriken, hicbir parametre seciminde
  kullanilmamis bir orneklem.

  Shadow mode tam olarak bunu uretir. Her gun sinyaller kaydedilir,
  5 gun sonra sonuclari islenir ve karar YALNIZCA bu taze orneklemle
  verilir. O orneklemde arama yapilmadigi icin coklu test duzeltmesi
  gerekmez.

NE YAPMAZ:
  Emir gondermez, pozisyon acmaz, brokera dokunmaz. Bolum 4'un ikinci
  altin kurali: "Learn ve Reflect'in urettigi hicbir sey dogrudan
  canliya gitmez."

KAYIT DISIPLINI:
  Sinyal, sonucu bilinmeden ONCE muhurlenir (Bolum 17.1 ex-ante
  gerekce). Sonradan "aslinda bu sinyali almazdim" demek mumkun degil.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import numpy as np

from src.core.types import Signal
from src.utils.timeutils import ensure_utc, now_utc

log = logging.getLogger(__name__)


@dataclass
class ShadowSignal:
    """Kaydedilmis ama ISLEM YAPILMAMIS bir sinyal."""

    signal_id: str
    strategy: str
    strategy_version: str
    ticker: str
    direction: str
    recorded_at: datetime
    entry_price: float
    stop_price: float
    target_price: float
    confidence: float
    max_holding_days: float
    regime: str
    features: dict = field(default_factory=dict)
    neden_calismali: str = ""
    neden_yanilmis_olurum: str = ""

    is_backfill: bool = False
    """Bu kayit GERIYE DONUK mu uretildi?

    KRITIK AYRIM: shadow mode'un tum degeri ARANMAMIS veri uretmesinden
    gelir. Backfill ile uretilen kayitlar, stratejinin parametrelerinin
    SECILDIGI donemden gelir — yani zaten arandi ve coklu test sorununu
    COZMEZ.

    Ikisini ayni kovaya koymak, taze orneklemi kirletir ve shadow
    mode'u anlamsiz kilar. Bu yuzden degerlendirme varsayilan olarak
    YALNIZCA canli kayitlari sayar.
    """

    # --- olgunlastiktan sonra doldurulur ---
    matured_at: datetime | None = None
    exit_price: float | None = None
    exit_reason: str | None = None
    gross_return: float | None = None
    r_multiple: float | None = None

    @property
    def is_matured(self) -> bool:
        return self.r_multiple is not None

    @property
    def matures_on(self) -> date:
        return (self.recorded_at + timedelta(days=self.max_holding_days)).date()

    @property
    def risk_per_share(self) -> float:
        return abs(self.entry_price - self.stop_price)

    def mature(self, exit_price: float, exit_reason: str, at: datetime | None = None) -> None:
        """Sonucu isler. BIR KERE cagrilabilir.

        Tekrar cagrilmasi, sonucu bilerek kaydi degistirmek olurdu —
        ex-ante disiplininin (Bolum 17.1) ihlali.
        """
        if self.is_matured:
            raise ValueError(f"{self.signal_id} zaten olgunlastirildi — kayit degistirilemez")

        sign = 1 if self.direction == "long" else -1
        self.exit_price = exit_price
        self.exit_reason = exit_reason
        self.matured_at = ensure_utc(at) if at else now_utc()
        self.gross_return = (exit_price - self.entry_price) * sign / self.entry_price
        risk = self.risk_per_share
        self.r_multiple = (
            (exit_price - self.entry_price) * sign / risk if risk > 0 else 0.0
        )

    def as_dict(self) -> dict:
        return {
            "signal_id": self.signal_id,
            "strategy": self.strategy,
            "strategy_version": self.strategy_version,
            "ticker": self.ticker,
            "direction": self.direction,
            "recorded_at": self.recorded_at.isoformat(),
            "entry_price": self.entry_price,
            "stop_price": self.stop_price,
            "target_price": self.target_price,
            "confidence": self.confidence,
            "max_holding_days": self.max_holding_days,
            "regime": self.regime,
            "features": self.features,
            "neden_calismali": self.neden_calismali,
            "neden_yanilmis_olurum": self.neden_yanilmis_olurum,
            "is_backfill": self.is_backfill,
            "matured_at": self.matured_at.isoformat() if self.matured_at else None,
            "exit_price": self.exit_price,
            "exit_reason": self.exit_reason,
            "gross_return": self.gross_return,
            "r_multiple": self.r_multiple,
        }

    @classmethod
    def from_dict(cls, payload: dict) -> ShadowSignal:
        record = cls(
            signal_id=payload["signal_id"],
            strategy=payload["strategy"],
            strategy_version=payload["strategy_version"],
            ticker=payload["ticker"],
            direction=payload["direction"],
            recorded_at=datetime.fromisoformat(payload["recorded_at"]),
            entry_price=payload["entry_price"],
            stop_price=payload["stop_price"],
            target_price=payload["target_price"],
            confidence=payload["confidence"],
            max_holding_days=payload["max_holding_days"],
            regime=payload["regime"],
            features=payload.get("features", {}),
            neden_calismali=payload.get("neden_calismali", ""),
            neden_yanilmis_olurum=payload.get("neden_yanilmis_olurum", ""),
            is_backfill=payload.get("is_backfill", False),
        )
        if payload.get("matured_at"):
            record.matured_at = datetime.fromisoformat(payload["matured_at"])
            record.exit_price = payload.get("exit_price")
            record.exit_reason = payload.get("exit_reason")
            record.gross_return = payload.get("gross_return")
            record.r_multiple = payload.get("r_multiple")
        return record


def make_signal_id(signal: Signal, recorded_at: datetime) -> str:
    """Deterministik kimlik — ayni sinyal iki kere kaydedilmez."""
    import hashlib

    raw = (
        f"{signal.strategy}|{signal.strategy_version}|{signal.ticker}|"
        f"{signal.direction.value}|{ensure_utc(recorded_at).date()}"
    )
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


@dataclass
class ShadowEvaluation:
    """Taze (aranmamis) orneklemin degerlendirmesi."""

    strategy: str
    strategy_version: str
    matured: list[ShadowSignal]
    pending: int
    started_at: datetime | None
    required_sample: int
    backfill_count: int = 0
    """Degerlendirmeye DAHIL EDILMEYEN geriye donuk kayit sayisi."""

    @property
    def n(self) -> int:
        return len(self.matured)

    @property
    def r_values(self) -> np.ndarray:
        return np.array([s.r_multiple for s in self.matured if s.r_multiple is not None])

    @property
    def expectancy_r(self) -> float:
        values = self.r_values
        return float(values.mean()) if len(values) else 0.0

    @property
    def t_stat(self) -> float:
        values = self.r_values
        if len(values) < 2:
            return 0.0
        se = values.std(ddof=1) / np.sqrt(len(values))
        return float(values.mean() / se) if se > 0 else 0.0

    @property
    def win_rate(self) -> float:
        values = self.r_values
        return float((values > 0).mean()) if len(values) else 0.0

    @property
    def profit_factor(self) -> float:
        values = self.r_values
        wins, losses = values[values > 0].sum(), -values[values < 0].sum()
        if losses <= 0:
            return 999.0 if wins > 0 else 0.0
        return float(wins / losses)

    @property
    def has_enough_sample(self) -> bool:
        return self.n >= self.required_sample

    @property
    def days_running(self) -> int:
        if self.started_at is None:
            return 0
        return (now_utc() - self.started_at).days

    def verdict(self) -> tuple[bool, str]:
        """Shadow mode kapisi.

        COKLU TEST DUZELTMESI YOK — ve olmamali. Bu orneklemde hicbir
        arama yapilmadi; strateji parametreleri ONCEDEN sabitlenmisti.
        Duzeltme, arama cezasidir; arama yoksa ceza da yoktur.

        Bu yuzden shadow mode'un tek isi TEMIZ KALMASIDIR: burada
        parametre degistirmek, orneklemi kirletir ve tum degerini yok
        eder.
        """
        if not self.has_enough_sample:
            return False, (
                f"orneklem yetersiz: {self.n}/{self.required_sample} "
                f"({self.pending} bekliyor, {self.days_running} gundur calisiyor)"
            )
        if self.expectancy_r <= 0:
            return False, f"beklenti negatif: {self.expectancy_r:+.4f}R"
        if self.t_stat < 2.0:
            return False, f"t={self.t_stat:.2f} < 2.0 — sanstan ayirt edilemiyor"
        return True, (
            f"TAZE ORNEKLEMDE DOGRULANDI: {self.expectancy_r:+.4f}R, "
            f"t={self.t_stat:.2f}, n={self.n}"
        )

    def render(self) -> str:
        ok, reason = self.verdict()
        lines = [
            f"SHADOW MODE — {self.strategy} v{self.strategy_version}",
            "─" * 62,
            f"  calisma suresi   : {self.days_running} gun",
        ]
        if self.backfill_count:
            lines.append(
                f"  [backfill        : {self.backfill_count} kayit — DEGERLENDIRMEYE "
                "DAHIL DEGIL, aranmis donemden]"
            )
        lines += [
            f"  olgunlasan sinyal: {self.n}  (hedef {self.required_sample})",
            f"  bekleyen         : {self.pending}",
        ]
        if self.n:
            lines += [
                f"  beklenti         : {self.expectancy_r:+.4f} R",
                f"  t-istatistigi    : {self.t_stat:+.2f}",
                f"  kazanma orani    : %{self.win_rate * 100:.1f}",
                f"  profit factor    : {self.profit_factor:.3f}",
            ]
        lines += [
            "─" * 62,
            f"  KAPI: {'GECTI' if ok else 'BEKLIYOR'} — {reason}",
        ]
        if ok:
            lines += [
                "",
                "  Bu orneklemde ARAMA YAPILMADI, bu yuzden coklu test",
                "  duzeltmesi gerekmez. Sonraki adim: walk-forward ve",
                "  Faz 3 kapilari (Bolum 22).",
            ]
        return "\n".join(lines)
