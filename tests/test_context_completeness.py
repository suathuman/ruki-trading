"""Baglam butunlugu — stratejilerin ihtiyaci GERCEKTEN karsilaniyor mu?

YAKALANAN GERCEK HATA:
  earnings_drift, `ctx.extras["sue"]` yoksa hicbir sinyal uretmez
  (Bolum 10.1: SUE bilinmiyorsa karar verilmez). Backtest bu degeri
  dolduruyordu; ORKESTRATOR HIC DOLDURMUYORDU.

  Sonuc sessizdi: demo bir ay doner, tek islem acmaz ve bu "sinyal
  cikmadi" diye okunurdu — oysa strateji hic calisamiyordu.

  Kok sebep mimariydi: yukleyici `scripts/` icindeydi ve `src/`
  oradan import edemiyordu. Backtest betikten cagirdigi icin
  calisiyordu, canli calismiyordu.

BU DOSYANIN ISI:
  Ayni hata sinifinin tekrar etmesini engellemek. Bir strateji
  acilirsa ve ihtiyaci karsilanmiyorsa, testler kirilir — demo bir
  ay bosa donmez.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STRATEGY_DIR = ROOT / "src" / "strategies"


def _required_extras(source: str) -> set[str]:
    """Strateji kodunun `ctx.extras.get("X")` ile istedigi anahtarlar."""
    tree = ast.parse(source)
    keys: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr != "get":
            continue
        target = func.value
        if (
            isinstance(target, ast.Attribute)
            and target.attr == "extras"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            keys.add(node.args[0].value)
    return keys


def _enabled_strategies() -> set[str]:
    import yaml

    from src.config.loader import CONFIG_DIR, _deep_merge

    base = yaml.safe_load((CONFIG_DIR / "base.yaml").read_text())
    overlay = yaml.safe_load((CONFIG_DIR / "demo.yaml").read_text())
    merged = _deep_merge(base, overlay)
    return {
        name for name, cfg in (merged.get("strategies") or {}).items()
        if isinstance(cfg, dict) and cfg.get("enabled")
    }


def _orchestrator_provided_extras() -> set[str]:
    """Orkestratorun `_context_extras` ile URETTIGI anahtarlar.

    IKI YAZIM BICIMI DE TANINIR:
        return {"sue": ...}        sozluk literali
        extras["sue"] = ...        tek tek atama

    Ilk surum yalnizca literali taniyordu ve bu, bekcinin kendisini
    kirilgan yapiyordu: ikinci bir strateji eklenince `_context_extras`
    dogal olarak birikimli yazima gecti ve test, saglanan anahtarlari
    goremeyip YANLIS alarm verdi. Bir bekcinin kendi tespit yontemi
    yuzunden dusmesi, koruma diye yazildigi seyden daha tehlikelidir —
    cunku insan onu susturmaya egilimlidir.
    """
    source = (ROOT / "src" / "orchestrator.py").read_text()
    tree = ast.parse(source)
    keys: set[str] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.FunctionDef) and node.name == "_context_extras"):
            continue
        for inner in ast.walk(node):
            if isinstance(inner, ast.Dict):
                for key in inner.keys:
                    if isinstance(key, ast.Constant) and isinstance(key.value, str):
                        keys.add(key.value)
            elif isinstance(inner, ast.Subscript):
                idx = inner.slice
                if isinstance(idx, ast.Constant) and isinstance(idx.value, str):
                    keys.add(idx.value)
    return keys


class TestExtrasAreProvided:
    def test_enabled_strategies_get_what_they_need(self):
        """Acik her stratejinin istedigi extras, orkestrator tarafindan
        URETILIYOR olmali.

        Bu test, "backtest'te var canlida yok" sinifinin tamamini
        kapatir.
        """
        provided = _orchestrator_provided_extras()
        enabled = _enabled_strategies()
        assert enabled, "demo'da hicbir strateji acik degil"

        missing: dict[str, set[str]] = {}
        for path in STRATEGY_DIR.glob("*.py"):
            if path.stem not in enabled:
                continue
            needed = _required_extras(path.read_text())
            gap = needed - provided
            if gap:
                missing[path.stem] = gap

        assert not missing, (
            f"Acik stratejiler karsilanmayan baglam istiyor: {missing}. "
            "Bu strateji canlida HIC sinyal uretmez ve hata sessizdir."
        )

    def test_earnings_drift_needs_sue(self):
        """Bekcinin kendisi dogru mu — earnings_drift gercekten sue istiyor."""
        source = (STRATEGY_DIR / "earnings_drift.py").read_text()
        needed = _required_extras(source)
        assert "sue" in needed
        assert "days_since_filing" in needed

    def test_orchestrator_provides_sue(self):
        provided = _orchestrator_provided_extras()
        assert "sue" in provided
        assert "days_since_filing" in provided


class TestLoaderLivesInLibrary:
    def test_surprise_loader_importable_from_src(self):
        """Yukleyici `src/` icinden import edilebilmeli.

        `scripts/` icinde olsaydi orkestrator onu cagiramazdi —
        hatanin kok sebebi tam olarak buydu.
        """
        from src.data.fundamentals import load_surprise_book, load_surprises

        assert callable(load_surprises)
        assert callable(load_surprise_book)

    def test_orchestrator_does_not_import_from_scripts(self):
        """`src/` ASLA `scripts/` icinden import etmemeli.

        Ettiginde calisir gorunur ama paketlenmis/servis olarak
        calisan sistemde kirilir.
        """
        for path in (ROOT / "src").rglob("*.py"):
            source = path.read_text()
            assert "from scripts" not in source and "import scripts" not in source, (
                f"{path.relative_to(ROOT)} scripts/ icinden import ediyor"
            )

    def test_book_loads_real_data(self):
        """Gercek veri dosyasi okunabiliyor olmali."""
        from src.data.fundamentals import DEFAULT_SURPRISES_PATH, load_surprise_book

        if not DEFAULT_SURPRISES_PATH.exists():
            pytest.skip("surpriz verisi indirilmemis")
        book = load_surprise_book()
        assert book.stats()["surprizler"] > 1000
