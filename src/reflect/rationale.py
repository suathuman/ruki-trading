"""Ex-ante gerekce (Bolum 17.1).

  "Sonradan yazilan gerekce her zaman uydurmadir. Olayi bildikten sonra
   kusursuz aciklama uretilir. Gerekce ONCE yazilmali ki sonra
   denetlenebilsin."

Bu modul o kurali MEKANIK olarak zorlar: bir islem kaydi ancak gerekcesi
onceden muhurlenmisse acilabilir. Muhur, pozisyon acilmadan once atilir
ve sonucun bilindigi hicbir anda degistirilemez.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime

from src.core.types import Signal
from src.risk.engine import RiskDecision
from src.utils.timeutils import ensure_utc, now_utc


class RationaleTamperError(RuntimeError):
    """Muhurlenmis gerekceyi degistirme girisimi."""


@dataclass(frozen=True)
class SealedRationale:
    """Muhurlenmis ex-ante gerekce.

    `seal` alani icerigin kriptografik ozetidir. Islem kapandiktan sonra
    biri gerekceyi "duzeltmeye" kalkarsa muhur tutmaz ve denetim bunu
    yakalar.
    """

    neden_calismali: str
    neden_yanilmis_olurum: str
    beklenen_deger_usd: float
    tahmini_maliyet_usd: float
    guven_skoru: float
    sealed_at: datetime
    seal: str
    context: dict = field(default_factory=dict)

    def verify(self) -> bool:
        return self.seal == _compute_seal(
            self.neden_calismali,
            self.neden_yanilmis_olurum,
            self.beklenen_deger_usd,
            self.tahmini_maliyet_usd,
            self.guven_skoru,
            self.sealed_at,
        )

    def assert_intact(self) -> None:
        if not self.verify():
            raise RationaleTamperError(
                "ex-ante gerekce muhru tutmuyor — gerekce sonradan degistirilmis"
            )

    def as_dict(self) -> dict:
        return {
            "neden_calismali": self.neden_calismali,
            "neden_yanilmis_olurum": self.neden_yanilmis_olurum,
            "beklenen_deger_usd": round(self.beklenen_deger_usd, 4),
            "tahmini_maliyet_usd": round(self.tahmini_maliyet_usd, 4),
            "guven_skoru": round(self.guven_skoru, 4),
            "sealed_at": self.sealed_at.isoformat(),
            "seal": self.seal,
            **({"context": self.context} if self.context else {}),
        }

    def render(self) -> str:
        return (
            f"NEDEN CALISMALI: {self.neden_calismali}\n"
            f"NEDEN YANILMIS OLURUM: {self.neden_yanilmis_olurum}\n"
            f"Beklenen deger: {self.beklenen_deger_usd:.2f} $ | "
            f"Tahmini maliyet: {self.tahmini_maliyet_usd:.2f} $ | "
            f"Guven: {self.guven_skoru:.2f}"
        )


def _compute_seal(
    why: str, why_not: str, ev: float, cost: float, confidence: float, at: datetime
) -> str:
    payload = json.dumps(
        {
            "why": why,
            "why_not": why_not,
            "ev": round(ev, 6),
            "cost": round(cost, 6),
            "confidence": round(confidence, 6),
            "at": ensure_utc(at).isoformat(),
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def seal_rationale(
    signal: Signal,
    decision: RiskDecision,
    expected_value_usd: float,
    estimated_cost_usd: float,
    extra_context: dict | None = None,
    at: datetime | None = None,
) -> SealedRationale:
    """Pozisyon ACILMADAN ONCE cagrilir.

    Raises:
        ValueError: gerekce alanlarindan biri bossa. Gerekcesiz islem
            acilamaz — bu bir uyari degil, bir engeldir.
    """
    why = (signal.rationale.neden_calismali or "").strip()
    why_not = (signal.rationale.neden_yanilmis_olurum or "").strip()
    if not why or not why_not:
        raise ValueError("ex-ante gerekce eksik — gerekcesiz pozisyon acilmaz (Bolum 17.1)")

    sealed_at = ensure_utc(at) if at else now_utc()
    context = dict(extra_context or {})
    context.update(
        {
            "strategy": signal.strategy,
            "strategy_version": signal.strategy_version,
            "regime": signal.regime.value,
            "entry": signal.entry_price,
            "stop": signal.stop_price,
            "target": signal.target_price,
            "reward_risk": round(signal.reward_risk, 3),
        }
    )
    if decision.leverage is not None:
        context["leverage"] = decision.leverage.leverage
        context["calibration_locked"] = decision.leverage.calibration_locked
    if decision.size is not None:
        context["size"] = decision.size.size
        context["notional_usd"] = round(decision.size.notional_usd, 2)

    return SealedRationale(
        neden_calismali=why,
        neden_yanilmis_olurum=why_not,
        beklenen_deger_usd=expected_value_usd,
        tahmini_maliyet_usd=estimated_cost_usd,
        guven_skoru=signal.confidence,
        sealed_at=sealed_at,
        seal=_compute_seal(why, why_not, expected_value_usd, estimated_cost_usd, signal.confidence, sealed_at),
        context=context,
    )
