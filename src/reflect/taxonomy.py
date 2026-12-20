"""Hata taksonomisi (Bolum 17.3) — modulun kalbi.

Her kayip bes kategoriden birine atanir:

| Kod | Anlami                          | Aksiyon                      |
|-----|---------------------------------|------------------------------|
| A   | Strateji mantigi yanlisti       | Strateji revizyon adayi      |
| B   | Strateji dogru, rejim yanlisti  | Rejim filtresi sikilastir    |
| C   | Yurutme kotuydu (slipaj/kismi)  | Yurutme modulu duzeltmesi    |
| D   | Pozisyon boyutu yanlisti        | Risk motoru ayari            |
| E   | DOGRU KARAR, KOTU SONUC         | HICBIR SEY YAPMA             |

E KATEGORISI PROJENIN EN ONEMLI KAVRAMIDIR (Bolum 17.3):

  "Pozitif beklenen degerli bir sistemde islemlerin %40-55'i zarar eder
   ve bu tamamen normaldir. Bu ayrimi yapamayan sistem, her kayiptan
   sonra kendini 'duzelterek' edge'ini yok eder. Insanlarin hesap
   patlatma sebebi tam olarak budur."

  KURAL: Bir islem E ise, sonuc ne olursa olsun HICBIR PARAMETRE DEGISMEZ.

Bu kural burada bir yorum degil, `ParameterChangeGuard` ile mekanik
olarak zorlanan bir kisittir.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from src.backtest.metrics import TradeRecord


class ErrorCategory(str, Enum):
    A = "A"  # strateji mantigi
    B = "B"  # rejim
    C = "C"  # yurutme
    D = "D"  # boyutlandirma
    E = "E"  # dogru karar, kotu sonuc

    @property
    def description(self) -> str:
        return {
            "A": "strateji mantigi yanlisti",
            "B": "strateji dogru, rejim yanlisti",
            "C": "yurutme kotuydu (slipaj / kismi dolum)",
            "D": "pozisyon boyutu yanlisti",
            "E": "dogru karar, kotu sonuc",
        }[self.value]

    @property
    def action(self) -> str:
        return {
            "A": "strateji revizyon adayi",
            "B": "rejim filtresi sikilastirma adayi",
            "C": "yurutme modulu duzeltme adayi",
            "D": "risk motoru ayar adayi",
            "E": "HICBIR SEY YAPMA",
        }[self.value]

    @property
    def allows_parameter_change(self) -> bool:
        """E kategorisi hicbir parametre degisikligini tetikleyemez."""
        return self is not ErrorCategory.E


@dataclass(frozen=True)
class Classification:
    category: ErrorCategory
    rationale: str
    evidence: dict = field(default_factory=dict)

    def __str__(self) -> str:
        return f"{self.category.value} ({self.category.description}): {self.rationale}"


@dataclass
class ClassificationInputs:
    """Siniflandirma icin gereken baglam.

    Bu degerlerin hepsi ex-ante snapshot'tan ve gerceklesen dolumdan
    gelir — sonradan yeniden hesaplanmaz.
    """

    trade: TradeRecord
    realized_slippage_usd: float = 0.0
    modeled_slippage_usd: float = 0.0
    was_partial_fill: bool = False
    regime_at_entry: str | None = None
    regime_at_exit: str | None = None
    strategy_active_regimes: set[str] = field(default_factory=set)
    risk_pct_used: float = 0.0
    risk_pct_limit: float = 0.01
    mae_atr: float | None = None  # maksimum aleyhte hareket, ATR cinsinden
    stop_distance_atr: float | None = None


# Slipaj modeli bu kat asilirsa yurutme suclanir.
SLIPPAGE_BLAME_MULTIPLE = 1.5
# Kayip, riskin bu katini asarsa boyutlandirma suclanir.
SIZING_BLAME_MULTIPLE = 1.25


def classify(inputs: ClassificationInputs) -> Classification:
    """Bir kaybi siniflandirir.

    SIRA ONEMLI ve muhafazakardan spekulatife dogru gider:
      C (olculebilir yurutme hatasi) -> D (olculebilir boyut hatasi)
      -> B (olculebilir rejim uyumsuzlugu) -> E (varsayilan) -> A

    A (strateji mantigi yanlis) EN SON gelir ve TEK bir islemle
    atanmaz — cunku tek bir islemden strateji mantigi hakkinda cikarim
    yapmak, Bolum 17.6'nin yasakladigi seyin ta kendisidir. A ancak
    kumeleme analizinde (clustering.py) bir ORUNTU gorulurse atanir.
    """
    t = inputs.trade

    if t.pnl_usd >= 0:
        return Classification(
            ErrorCategory.E,
            "islem kar etti — siniflandirma yalnizca kayiplar icindir",
            {"pnl": round(t.pnl_usd, 2)},
        )

    # --- C: yurutme ---
    if inputs.was_partial_fill:
        return Classification(
            ErrorCategory.C,
            "kismi dolum: planlanan pozisyonun tamami alinamadi",
            {"partial": True},
        )
    if inputs.modeled_slippage_usd > 0:
        ratio = inputs.realized_slippage_usd / inputs.modeled_slippage_usd
        if ratio > SLIPPAGE_BLAME_MULTIPLE:
            return Classification(
                ErrorCategory.C,
                f"gerceklesen slipaj modelin {ratio:.1f} kati "
                f"({inputs.realized_slippage_usd:.2f} $ vs {inputs.modeled_slippage_usd:.2f} $)",
                {"slippage_ratio": round(ratio, 3)},
            )

    # --- D: boyutlandirma ---
    if inputs.risk_pct_limit > 0 and inputs.risk_pct_used > inputs.risk_pct_limit * SIZING_BLAME_MULTIPLE:
        return Classification(
            ErrorCategory.D,
            f"islem riski %{inputs.risk_pct_used * 100:.2f}, limit %{inputs.risk_pct_limit * 100:.2f}",
            {"risk_pct_used": inputs.risk_pct_used},
        )

    # --- B: rejim ---
    entry_regime = inputs.regime_at_entry or t.regime
    if inputs.strategy_active_regimes and entry_regime not in inputs.strategy_active_regimes:
        return Classification(
            ErrorCategory.B,
            f"strateji {entry_regime} rejiminde tetiklendi ama aktif rejimleri "
            f"{sorted(inputs.strategy_active_regimes)}",
            {"regime_at_entry": entry_regime},
        )
    if (
        inputs.regime_at_exit
        and inputs.regime_at_entry
        and inputs.regime_at_exit != inputs.regime_at_entry
    ):
        return Classification(
            ErrorCategory.B,
            f"rejim pozisyon acikken {inputs.regime_at_entry} -> {inputs.regime_at_exit} degisti; "
            "tez rejime bagliydi",
            {"regime_shift": f"{inputs.regime_at_entry}->{inputs.regime_at_exit}"},
        )

    # --- E: varsayilan ---
    # Olculebilir bir hata bulunamadiysa karar dogruydu, sonuc kotu cikti.
    # Bu, sistemin en cok ihtiyac duydugu cevaptir.
    return Classification(
        ErrorCategory.E,
        "olculebilir bir yurutme, boyut veya rejim hatasi yok — dogru karar, kotu sonuc",
        {
            "exit_reason": t.exit_reason,
            "mae_atr": inputs.mae_atr,
            "note": "pozitif beklenen degerli sistemde islemlerin %40-55'i zarar eder",
        },
    )


class ParameterChangeGuard:
    """E kategorisinin parametre degistirmesini MEKANIK olarak engeller.

    Bolum 17.3'un kurali ("bir islem E ise hicbir parametre degismez")
    bir niyet beyani degil, kod duzeyinde bir kisittir. Reflect'in
    onerdigi her degisiklik bu kapidan gecer.
    """

    def __init__(self, min_cases: int, cadence_days: int) -> None:
        self.min_cases = min_cases
        self.cadence_days = cadence_days

    def evaluate(
        self, classifications: list[Classification], days_since_last_change: int | None = None
    ) -> tuple[bool, str]:
        """Bu kanit kumesi bir parametre degisikligini hakli kiliyor mu?

        Returns:
            (izin_var_mi, gerekce)
        """
        if not classifications:
            return False, "kanit yok"

        actionable = [c for c in classifications if c.category.allows_parameter_change]
        e_count = len(classifications) - len(actionable)

        if not actionable:
            return False, (
                f"{e_count} islemin tamami E kategorisinde (dogru karar, kotu sonuc) — "
                "HICBIR PARAMETRE DEGISMEZ (Bolum 17.3)"
            )

        if len(actionable) < self.min_cases:
            return False, (
                f"aksiyon alinabilir vaka {len(actionable)} < minimum {self.min_cases} "
                f"(E kategorisindeki {e_count} islem sayilmaz)"
            )

        if days_since_last_change is not None and days_since_last_change < self.cadence_days:
            return False, (
                f"son degisiklikten {days_since_last_change} gun gecti, "
                f"minimum {self.cadence_days} gun (Bolum 17.6)"
            )

        return True, f"{len(actionable)} aksiyon alinabilir vaka, kadans doldu"

    def filter_actionable(self, classifications: list[Classification]) -> list[Classification]:
        """E kategorisini ELER. Sayim ve oruntu analizi bunun uzerinde yapilir."""
        return [c for c in classifications if c.category.allows_parameter_change]


def distribution(classifications: list[Classification]) -> dict[str, int]:
    """A-E dagilimi (haftalik raporun 'Hata dagilimi' satiri)."""
    out = dict.fromkeys("ABCDE", 0)
    for c in classifications:
        out[c.category.value] += 1
    return out
