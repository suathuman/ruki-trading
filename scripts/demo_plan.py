#!/usr/bin/env python
"""DEMO PLANI — nerede duruyoruz, sirada ne var.

2.000 $ ile demo baslangici icin asamali plan. Her asamanin bir GIRIS
KOSULU, bir CIKTISI ve bir KARAR KAPISI vardir. Betik her calistiginda
hangi asamada oldugumuzu VERIYE bakarak soyler — tahmin etmez.

PLANIN TEMEL AYRIMI:
  Demo'nun isi para kazanmak DEGIL, iki soruyu cevaplamak:
    1. Boru hatti gercek broker'la dogru calisiyor mu?  (Faz 3b)
    2. Olctugumuz edge ILERI ORNEKTE de var mi?          (Faz 3c)

  Ikinci soru belirleyicidir. Elimizdeki tek pozitif sinyal
  (earnings_drift) Bonferroni'yi gecmiyor; yani gecmis veride gorulen
  edge, arama sansi da olabilir. Bunu ancak ARANMAMIS bir ornekte
  gorerek cozeriz — demo tam olarak o ornegi uretir.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"

SHADOW_TARGET = 100
"""Bonferroni testini anlamli yapacak ileri ornek buyuklugu."""

OPTIONS_TARGET_DAYS = 60
"""Opsiyon sinyalinin olculebilir olmasi icin gereken is gunu."""


@dataclass
class Step:
    name: str
    done: bool
    detail: str = ""
    blocking: bool = True

    def render(self) -> str:
        mark = "X" if self.done else (" " if self.blocking else "-")
        line = f"    [{mark}] {self.name}"
        if self.detail:
            line += f"\n          {self.detail}"
        return line


@dataclass
class Phase:
    title: str
    goal: str
    steps: list[Step] = field(default_factory=list)
    gate: str = ""

    @property
    def complete(self) -> bool:
        return all(s.done for s in self.steps if s.blocking)

    def render(self) -> str:
        status = "TAMAM" if self.complete else "DEVAM EDIYOR"
        out = [f"  {self.title}  [{status}]", f"    Amac: {self.goal}", ""]
        out += [s.render() for s in self.steps]
        if self.gate:
            out += ["", f"    KARAR KAPISI: {self.gate}"]
        return "\n".join(out)


def _shadow_counts() -> tuple[int, int]:
    """(toplam kayit, degerlendirmeye giren)."""
    path = DATA / "shadow_signals.jsonl"
    if not path.exists():
        return 0, 0
    total = forward = 0
    for line in path.read_text().splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        total += 1
        if not row.get("is_backfill"):
            forward += 1
    return total, forward


def _options_days() -> int:
    path = DATA / "options_snapshots.jsonl"
    if not path.exists():
        return 0
    days = set()
    for line in path.read_text().splitlines():
        try:
            days.add(json.loads(line)["day"])
        except (json.JSONDecodeError, KeyError):
            continue
    return len(days)


def build_phases() -> list[Phase]:
    has_keys = all(
        os.environ.get(k) for k in
        ("CAPITAL_API_KEY", "CAPITAL_IDENTIFIER", "CAPITAL_PASSWORD")
    )
    _, forward = _shadow_counts()
    options_days = _options_days()

    faz0 = Phase(
        title="FAZ 0 — BAGLANTI",
        goal="Sistem gercek broker'la konusabiliyor mu?",
        gate="9 kontrolun 9'u gecmeli. Biri bile kalirsa ilerlenmez.",
        steps=[
            Step(".env'e Capital.com DEMO anahtarlari girildi", has_keys,
                 "" if has_keys else
                 "CAPITAL_API_KEY, CAPITAL_IDENTIFIER, CAPITAL_PASSWORD. "
                 "Anahtar icin hesapta 2FA acik olmali (Capital.com sarti)."),
            Step("verify_demo.py 9 kontrolu geciyor", False,
                 "ruki verify_demo --with-order"),
            Step("24 saat kesintisiz oturum", False,
                 "ruki verify_demo --soak 60  (once kisa test)"),
        ],
    )

    faz3b = Phase(
        title="FAZ 3b — BORU HATTI (1-2 hafta)",
        goal="Emir/mutabakat/kopma dogru calisiyor mu? PnL'e BAKILMAZ.",
        gate=("Bir hafta kesintisiz calisma + mutabakat uyusmazligi yok + "
              "stopsuz pozisyon hic olusmadi."),
        steps=[
            Step("Sistem demo modda calisiyor", False,
                 "ruki start"),
            Step("Gunluk saglik raporu temiz", False,
                 "ruki check_health"),
            Step("Opsiyon verisi birikmeye basladi", options_days > 0,
                 f"{options_days} gun birikti "
                 f"(olcum icin {OPTIONS_TARGET_DAYS} gun gerekiyor)",
                 blocking=False),
        ],
    )

    faz3c = Phase(
        title="FAZ 3c — ILERI ORNEK (3-4 ay)",
        goal="Olculen edge ARANMAMIS ornekte de var mi?",
        gate=(f"n>={SHADOW_TARGET} ileri sinyal. Bonferroni'yi GECERSE risk "
              "yarim Kelly'ye (%4.3) cikar; GECMEZSE strateji durur."),
        steps=[
            Step(f"Shadow mode ileri ornek n>={SHADOW_TARGET}",
                 forward >= SHADOW_TARGET,
                 f"su an {forward} (backfill sayilmaz — aranan donem "
                 "degerlendirmeye giremez)"),
            Step(f"Opsiyon verisi >={OPTIONS_TARGET_DAYS} is gunu",
                 options_days >= OPTIONS_TARGET_DAYS,
                 f"su an {options_days} gun", blocking=False),
            Step("Iceriden alim sinyali ileri ornekte olculdu", False,
                 "olculen en iyi aday: Sharpe 0.43, t=1.49 (esik 3.50)",
                 blocking=False),
        ],
    )

    return [faz0, faz3b, faz3c]


def _report_expectation() -> None:
    """Yururlukteki AYARIN olculen beklentisi.

    Sabit metin yazmak yerine config'ten okunur: risk seviyesi
    degistiginde bu bolumun sessizce eskimemesi icin.
    """
    from src.analysis.target_seeker import minimum_risk_for_target
    from src.config.loader import load_config

    try:
        config = load_config(cli_env="demo", env={"RUKI_ENV": "demo"})
        risk = config.risk.risk_per_trade_pct
    except SystemExit:
        print("  (beklenti icin RUKI_ENV=demo gerekiyor)")
        return

    print(f"  YURURLUKTEKI AYAR: islem basina risk %{risk * 100:.0f}")
    print()

    if risk >= 0.20:
        print("  HEDEF ARAYICI AYAR — olculen sonuclari:")
        for target in (10.0, 15.0):
            result = minimum_risk_for_target(
                target, 0.53, 1.06, 34, paths=15_000
            )
            print(f"    {target:>4.0f}x'e ulasma : %{result.hit_probability * 100:>5.2f}"
                  f"   iflas: %{result.ruin_probability * 100:.1f}")
        print("    12 ay sonunda : medyan 520 $, iflas %97.9")
        print()
        print("  Bu ayar 10x'i mumkun kilan EN IYI ayardir; 10x'i OLASI")
        print("  kilan bir ayar yoktur. Fark edge'den gelir:")
        print("    gereken Sharpe 7.43  |  olculen en iyi sinyal 0.43")
        print()
        print("  DUSURME YOLU: ruki decide")
        print("    Yarim Kelly (%4.3) edge sahte cikarsa 12 ayda 1.333 $")
        print("    birakiyor; bu ayar 515 $ birakiyor.")
    else:
        print("  Olculen edge ile aylik tavan 1.10x (yarim Kelly).")
        print("  Ilk ay 2.000 $ -> ~2.050 $ beklenir.")
        print()
        print("  ARTIRMA KOSULU: Faz 3c kapisini gecmek. Once kanit, sonra risk.")


def main() -> int:
    phases = build_phases()
    _, forward = _shadow_counts()

    print("=" * 84)
    print("DEMO PLANI — 2.000 $ ile baslangic")
    print("=" * 84)
    print()
    print("  Demo'nun isi para kazanmak DEGIL. Iki soruyu cevaplamak:")
    print("    1. Boru hatti gercek broker'la dogru calisiyor mu?")
    print("    2. Olctugumuz edge ILERI ORNEKTE de var mi?")
    print()
    print("  Ikincisi belirleyici: earnings_drift Bonferroni'yi gecmiyor,")
    print("  yani gecmiste gorulen edge arama sansi da olabilir. Bunu")
    print("  ancak ARANMAMIS bir ornekte gorerek cozeriz — demo o ornegi")
    print("  uretir. Bu yuzden ilk aylarin cikti birimi dolar degil, VERI.")
    print()

    for phase in phases:
        print("-" * 84)
        print(phase.render())
        print()

    print("=" * 84)
    current = next((p for p in phases if not p.complete), None)
    if current is None:
        print("  Tum asamalar tamam.")
    else:
        pending = [s for s in current.steps if not s.done and s.blocking]
        print(f"  SIRADAKI: {current.title}")
        if pending:
            print(f"    -> {pending[0].name}")
            if pending[0].detail:
                print(f"       {pending[0].detail}")
    print()
    _report_expectation()
    print("=" * 84)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
