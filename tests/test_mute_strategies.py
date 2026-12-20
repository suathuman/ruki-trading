"""Yapisal sessizlik — "acik ama asla islem actiramaz" durumu.

YAKALANAN GERCEK HATA:
  earnings_drift `max_confidence()` icinde 0.70 BEYAN ediyordu ama
  formulu oraya cikamiyordu:

      confidence = min(0.70, 0.45 + 0.05 * min(sue - min_sue, 3.0))
                 = 0.45 + 0.15 = 0.60     (gercek tavan)

  Konfluens esigi 0.65 oldugu icin 128 uretilen sinyalin SIFIRI
  esigi geciyordu. Strateji "acik" gorunuyor, hicbir hata vermiyor,
  hic islem actirmiyordu.

  Yapisal sessizlik kontrolu vardi ama BEYAN EDILEN degere
  guveniyordu — yani kontrolun kendisi yanlis girdiyle calisiyordu.

IKINCI KATMAN:
  0.65 esigi UZLASMA icin tasarlandi (iki strateji ayni yonu
  gosterdiginde toplam esigi asar). Demo tek strateji calistiriyor;
  uzlasma esigini tek katilimciya uygulamak matematiksel olarak
  anlamsiz. Demo esigi dusuruldu, paper/live 0.65 kaliyor.

UCUNCU KATMAN — AYNI HATANIN BIR ALT KATI:
  Esik 0.50'ye indikten sonra da hic islem acilmadi. Kontrol yine
  eksik girdiyle calisiyordu: `agirlik x guven`e bakiyordu, oysa
  esikle kiyaslanan deger CARPANLARLA kirpilmis skordur.

      skor = Σ(agirlik x guven) x rejim_carpani x likidite_carpani

  earnings_drift tanimi geregi kazanc aciklamasi sonrasi hisselerde
  calisir; onlar high_vol rejimindedir ve carpan 0.7'dir:

      0.60 x 0.7 = 0.42  <  0.50

  Canlida olculdu: 295 ham sinyal, hicbiri esigi gecmedi.

  Bu yuzden sessizlik iki ayri sinifa ayrilir:
    TAM   — hicbir rejimde gecemez. Her ortamda hatadir.
    KISMI — bazi rejimlerde gecemez. Tek strateji calistiran bir
            ortamda hatadir (birlesecek partner yok); cok strateji
            calistiran ortamda uzlasma esiginin TASARIM AMACIDIR.
"""

from __future__ import annotations

import pytest
import yaml

from src.config.loader import CONFIG_DIR, _deep_merge
from src.config.schema import RukiConfig
from src.signals.aggregator import SignalAggregator
from src.strategies.base import build_default_registry


def _config(name: str) -> RukiConfig:
    base = yaml.safe_load((CONFIG_DIR / "base.yaml").read_text())
    overlay = yaml.safe_load((CONFIG_DIR / f"{name}.yaml").read_text())
    merged = _deep_merge(base, overlay)
    merged["environment"] = "demo" if name.startswith("demo") else name
    return RukiConfig.model_validate(merged)


class TestDeclaredMaxMatchesFormula:
    """Beyan edilen tavan, formulun URETTIGI tavanla ayni olmali."""

    def test_earnings_drift_declared_max_is_reachable(self):
        """max_confidence(), evaluate()'in gercekten uretebildigi deger olmali.

        Beyan formulden ayrisirsa yapisal sessizlik kontrolu yanlis
        girdiyle calisir ve sessiz stratejiyi kaciririr — tam olarak
        olan buydu (0.70 beyan, 0.60 gercek).
        """
        from src.strategies.earnings_drift import EarningsDrift

        strategy = EarningsDrift()
        params = strategy.params
        # evaluate() icindeki formulun tavani:
        formula_max = round(min(0.70, 0.45 + 0.05 * 3.0), 4)
        assert strategy.max_confidence() == pytest.approx(formula_max), (
            f"beyan {strategy.max_confidence()} != formul tavani {formula_max}; "
            "yapisal sessizlik kontrolu yanlis girdiyle calisir"
        )
        assert params.min_sue > 0

    def test_declared_max_never_exceeds_one(self):
        for strategy in build_default_registry().all():
            assert 0 < strategy.max_confidence() <= 1.0


class TestNoMuteStrategiesInConfigs:
    """Hicbir ortamda "acik ama sessiz" strateji olmamali."""

    @staticmethod
    def _aggregator_and_strategies(name):
        config = _config(name)
        strategies = build_default_registry().enabled(config.strategies)
        aggregator = SignalAggregator(
            config.signals.confluence_threshold,
            {s.name: config.strategies[s.name].weight for s in strategies},
        )
        return config, strategies, aggregator

    @pytest.mark.parametrize("name", ["demo", "paper"])
    def test_no_strategy_is_totally_mute(self, name):
        """Hicbir rejimde gecemeyen strateji HICBIR ortamda kabul edilemez.

        Bu, uzlasmayla da kurtarilamayan durum: strateji en iyi
        rejimde bile tek basina esige ulasamiyorsa "acik" olmasi
        yaniltici bir beyandir.
        """
        config, strategies, aggregator = self._aggregator_and_strategies(name)
        if not strategies:
            pytest.skip(f"{name}: acik strateji yok")

        verdicts = aggregator.structurally_mute(
            {s.name: s.max_confidence() for s in strategies}
        )
        total = {n: str(v) for n, v in verdicts.items() if v.is_total}
        assert not total, (
            f"{name} ortaminda HER REJIMDE sessiz strateji: {total}. Bu "
            f"stratejiler acik gorunur, hata vermez ve HIC islem actirmaz. "
            f"Esik {config.signals.confluence_threshold}."
        )

    @pytest.mark.parametrize("name", ["demo", "paper"])
    def test_single_strategy_env_has_no_regime_blind_spot(self, name):
        """Tek strateji calisan ortamda KISMI sessizlik de hatadir.

        Uzlasma esigi, birden fazla stratejinin toplamiyla asilmak
        uzere tasarlandi. Tek katilimci varsa toplayacak partner
        yoktur: stratejinin kor kaldigi her rejim, o rejim boyunca
        sistemin tamamen durmasi demektir.

        earnings_drift bunu canlida yasadi — kendi dogal rejimi olan
        high_vol'de tavani 0.42 iken esik 0.50'ydi.
        """
        config, strategies, aggregator = self._aggregator_and_strategies(name)
        if len(strategies) != 1:
            pytest.skip(f"{name} tek strateji calistirmiyor")

        verdicts = aggregator.structurally_mute(
            {s.name: s.max_confidence() for s in strategies}
        )
        assert not verdicts, (
            f"{name} TEK strateji calistiriyor ve {[str(v) for v in verdicts.values()]}. "
            f"Uzlasma esigini tek katilimciya uygulamak matematiksel olarak "
            f"anlamsiz; esik ({config.signals.confluence_threshold}) rejim "
            f"carpani dahil edilerek belirlenmeli."
        )

    def test_paper_keeps_consensus_threshold(self):
        """paper/live UZLASMA esigini korumali — demo'nun gevsemesi sizmasin."""
        assert _config("paper").signals.confluence_threshold >= 0.65


class TestParamOverrides:
    """Config'ten parametre gecersiz kilma."""

    def test_overrides_apply(self):
        """Config'teki deger kod varsayilaninin YERINE GECMELI.

        ONCE demo.yaml'daki somut sayiya (14) bakiyordu. O sayi
        olculup degistirilince test kirildi — ama kirilan sey
        MEKANIZMA degil, testin ezberledigi sayiydi. Simdi test kendi
        gecersiz kilmasini kuruyor: boylece ayar degerleri olcum
        sonucuna gore serbestce degisebilir ve test yalnizca
        "gecersiz kilma calisiyor mu" sorusunu yanitlar.
        """
        registry = build_default_registry()

        class Entry:
            enabled = True
            weight = 1.0
            params = {"max_days_since_filing": 7}

        strategies = registry.enabled({"earnings_drift": Entry()})
        drift = next(s for s in strategies if s.name == "earnings_drift")
        assert drift.params.max_days_since_filing == 7

    def test_code_default_is_the_measured_value(self):
        """Kod varsayilani OLCULEN deger olmali.

        Deger 2026-09-15'te 2'den 10'a cekildi: 2 hic olculmemisti ve
        olculdugunde EKSI cikti (Sharpe -0.35); 10 olculen tepedir
        (+1.18). Gerekce earnings_drift.py'de tablo halinde durur.

        Testin korudugu sey SAYI DEGIL ILKEDIR: calisan strateji ile
        olculen strateji ayni olmalidir. Bu yuzden burada tek bir
        somut deger sabitlenir ve degistirmek isteyen once olcumu
        gostermek zorunda kalir.
        """
        from src.strategies.earnings_drift import EarningsDrift

        assert EarningsDrift().params.max_days_since_filing == 10

    def test_unknown_param_is_rejected_loudly(self):
        """Yazim hatasi SESSIZCE YUTULMAMALI.

        Yutulsaydi "ayari degistirdim ama hicbir sey olmadi" seklinde
        ortaya cikardi ve bulunmasi zor olurdu.
        """
        registry = build_default_registry()

        class FakeEntry:
            enabled = True
            weight = 1.0
            params = {"bilinmeyen_parametre": 5}

        with pytest.raises(ValueError, match="bilinmeyen parametre"):
            registry.enabled({"earnings_drift": FakeEntry()})

    def test_override_does_not_leak_between_environments(self):
        """Bir ortamin ayari digerine SIZMAMALI.

        Kayittaki nesne yerinde degistirilseydi, bir ortamda yapilan
        gecersiz kilma ayni surecte yuklenen diger ortama da gecerdi
        ve iki hesap farkli sandigimiz ayni stratejiyi calistirirdi.
        """
        from src.strategies.earnings_drift import EarningsDrift

        varsayilan = EarningsDrift().params.max_days_since_filing
        registry = build_default_registry()

        class Entry:
            enabled = True
            weight = 1.0
            params = {"max_days_since_filing": varsayilan + 5}

        ozel = registry.enabled({"earnings_drift": Entry()})
        assert next(s for s in ozel if s.name == "earnings_drift") \
            .params.max_days_since_filing == varsayilan + 5

        assert EarningsDrift().params.max_days_since_filing == varsayilan, (
            "kayittaki nesne degistirilmis — ayar ortamlar arasi siziyor"
        )
        temiz = registry.enabled(_config("demo").strategies)
        drift = next((s for s in temiz if s.name == "earnings_drift"), None)
        if drift is not None:
            assert drift.params.max_days_since_filing == varsayilan
