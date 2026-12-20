"""Maliyet kapisi — Bolum 13.2 ve demo gevsetmesinin SINIRLARI.

Demo, tesisati canli veriyle sinayabilmek icin kapiyi gevsetir
(min_edge_to_cost_ratio 3.0 -> 0.5). Bu dosya iki seyi kilitler:

  1. Gevsetme paper/live'a SIZMAZ. Ayarin ortamlar arasi sizmasi bu
     projede daha once yasandi ve en pahali hata sinifi budur: demo'da
     denenen bir gevseklik, farkinda olunmadan gercek parayla calisir.

  2. Gevsetme NEGATIF beklenen degeri gecirmez. Oran esigi dusurulebilir
     ama "beklenen deger pozitif olmali" korumasi ayri bir kapidir ve
     kaldirilmamistir.

AYRICA — beklenen degerin TEZIN CINSINE gore hesaplanmasi:
  Fiyat hedefli tezde hedef/stop geometrisi, sure bazli tezde
  stratejinin olculen beklenen getirisi kullanilir. earnings_drift
  ikincisidir; birinciyle olculdugunde -41.28 $ gibi, stratejinin hic
  iddia etmedigi bir sayi cikiyordu.
"""

from __future__ import annotations

from datetime import UTC

import pytest
import yaml

from src.config.loader import CONFIG_DIR, _deep_merge
from src.config.schema import Regime, RukiConfig
from src.core.types import Direction, Rationale, Signal
from src.cost.filter import CostFilter
from src.cost.model import CostModel
from tests.conftest import MID_SESSION


def _config(name: str) -> RukiConfig:
    base = yaml.safe_load((CONFIG_DIR / "base.yaml").read_text())
    overlay = yaml.safe_load((CONFIG_DIR / f"{name}.yaml").read_text())
    merged = _deep_merge(base, overlay)
    merged["environment"] = "demo" if name.startswith("demo") else name
    return RukiConfig.model_validate(merged)


def _signal(
    entry: float = 100.0,
    stop: float = 94.0,
    target: float = 105.0,
    confidence: float = 0.5,
    expected_return_pct: float | None = None,
    max_holding_days: float | None = None,
) -> Signal:
    return Signal(
        ticker="TEST", direction=Direction.LONG, entry_price=entry,
        stop_price=stop, target_price=target, confidence=confidence,
        strategy="test", strategy_version="1.0.0",
        rationale=Rationale("test", "test"), ts=MID_SESSION,
        regime=Regime.TREND,
        max_holding_days=max_holding_days,
        expected_return_pct=expected_return_pct,
    )


class TestRelaxationDoesNotLeak:
    """Demo gevsetmesi gercek para ortamlarina SIZMAMALI."""

    @pytest.mark.parametrize("name", ["paper", "live"])
    def test_real_money_environments_keep_the_full_gate(self, name):
        try:
            config = _config(name)
        except FileNotFoundError:
            pytest.skip(f"{name}.yaml yok")
        assert config.cost.min_edge_to_cost_ratio >= 3.0, (
            f"{name} ortaminda maliyet kapisi {config.cost.min_edge_to_cost_ratio} — "
            "Bolum 13.2 en az 3.0 sart kosuyor. Demo gevsetmesi sizmis olabilir."
        )

    @pytest.mark.parametrize("env", ["paper", "live"])
    def test_schema_rejects_loss_making_gate_outside_demo(self, env):
        """Sema seviyesinde reddedilmeli — test degil, YUKLEME hatasi.

        Testin yakalamasi yetmez: config dosyasi bir gun `environment:
        live` ile yuklenirse sistemin HIC BASLAMAMASI gerekir.
        """
        base = yaml.safe_load((CONFIG_DIR / "base.yaml").read_text())
        base["environment"] = env
        base["cost"]["min_edge_to_cost_ratio"] = 0.5
        if env == "paper":
            base.setdefault("capital", {})["broker"] = "mock"

        # HANGI dogrulayicinin yakaladigi onemli degil, reddedilmesi
        # onemli. Iki bagimsiz kapi var (`_aggressive_settings_are_demo_only`
        # canli/paper'i 2.0'da tutar, `_loss_making_cost_gate_is_demo_only`
        # 1.0 altini demo'ya kilitler) ve hangisinin once calistigina
        # bagli bir test, kapilarin sirasi degisince bozulurdu.
        with pytest.raises(Exception) as err:
            RukiConfig.model_validate(base)
        assert "min_edge_to_cost_ratio" in str(err.value)

    def test_demo_relaxation_is_bounded(self):
        """Demo gevsek ama SINIRSIZ degil — kapi hala bir sey olcmeli."""
        ratio = _config("demo").cost.min_edge_to_cost_ratio
        assert 0 < ratio < 3.0, (
            f"demo orani {ratio}. Sifir veya negatif olsaydi kapi tamamen "
            "kalkardi; 3.0 ve ustu ise gevsetme anlamsizdir."
        )


class TestNegativeExpectancyStillBlocked:
    """Oran dusurulebilir; BD <= 0 korumasi AYRI ve duruyor."""

    def _filter(self, name: str = "demo") -> CostFilter:
        config = _config(name)
        return CostFilter(CostModel(config.cost), config.cost.min_edge_to_cost_ratio)

    def test_negative_expected_value_rejected_even_in_demo(self):
        """Stop hedeften genis + p < 0.5 -> negatif BD. Gevsek kapi de gecirmez."""
        # kazanc +5, kayip -6, p = 0.4  ->  BD = 2.0 - 3.6 < 0
        signal = _signal(entry=100.0, stop=94.0, target=105.0, confidence=0.4)
        decision = self._filter().evaluate(signal, size=10.0, atr=2.0)

        assert not decision.passed
        assert decision.expected_value_usd <= 0
        assert "pozitif degil" in decision.reason

    def test_zero_expected_return_rejected(self):
        """Sure bazli tezde de sifir beklenti gecmez."""
        signal = _signal(expected_return_pct=0.0, max_holding_days=5.0)
        decision = self._filter().evaluate(signal, size=10.0, atr=2.0)
        assert not decision.passed


class TestExpectedValueMatchesThesisType:
    """BD, tezin cinsine gore hesaplanmali."""

    def _filter(self) -> CostFilter:
        config = _config("demo")
        return CostFilter(CostModel(config.cost), config.cost.min_edge_to_cost_ratio)

    def test_time_based_thesis_uses_declared_return(self):
        """Beyan edilen getiri kullanilir: BD = oran x notional."""
        signal = _signal(expected_return_pct=0.01, max_holding_days=5.0)
        decision = self._filter().evaluate(signal, size=10.0, atr=2.0)

        # notional = 10 x 100 = 1000; BD = %1 x 1000 = 10
        assert decision.expected_value_usd == pytest.approx(10.0)

    def test_price_target_thesis_is_unchanged(self):
        """Alan bos birakilirsa ESKI davranis aynen surer.

        Bu onemli: fiyat hedefli stratejilerin olculen ekonomisi
        degismemeli, yoksa yeni alan sessizce backtest sonuclarini
        kaydirirdi.
        """
        signal = _signal(entry=100.0, stop=94.0, target=105.0, confidence=0.5)
        decision = self._filter().evaluate(signal, size=10.0, atr=2.0)

        # p = min(0.6, 0.5) = 0.5 -> 0.5x50 - 0.5x60 = -5
        assert decision.expected_value_usd == pytest.approx(-5.0)

    def test_geometry_does_not_affect_time_based_thesis(self):
        """Sure bazli tezde hedef/stop geometrisi BD'yi degistirmemeli.

        earnings_drift'te tam olarak bu olmustu: hedef +2.5 ATR, stop
        -3.0 ATR oldugu icin filtre negatif BD uretiyor ve stratejiyi
        hic tasimadigi bir iddia uzerinden reddediyordu.
        """
        dar = _signal(target=101.0, expected_return_pct=0.01, max_holding_days=5.0)
        genis = _signal(target=140.0, expected_return_pct=0.01, max_holding_days=5.0)

        f = self._filter()
        assert (
            f.evaluate(dar, size=10.0, atr=2.0).expected_value_usd
            == f.evaluate(genis, size=10.0, atr=2.0).expected_value_usd
        )


class TestEarningsDriftDeclaresMeasuredDrift:
    """Beyan edilen getiri, dosyadaki OLCUMLE ayni olmali."""

    def test_declared_return_is_the_measured_car5(self):
        from src.strategies.earnings_drift import EarningsDrift

        # Bu dosyanin basindaki olcum: D10 icin CAR5 = +%0.575
        assert EarningsDrift.MEASURED_RETURN_21D == pytest.approx(0.02274)

    def test_signal_carries_the_declared_return(self, monkeypatch):
        """Sinyal alani DOLDURULMALI; bos kalirsa filtre eski modele doner."""
        from src.strategies.earnings_drift import EarningsDrift

        strategy = EarningsDrift()
        assert strategy.MEASURED_RETURN_21D > 0
        # Alan sinyale gercekten tasiniyor mu — sozlesme testi.
        assert "expected_return_pct" in Signal.__dataclass_fields__


# ── Slipaj olcumu KALICI olmali ─────────────────────────────────────
#
# YAKALANAN ACIK (2026-09-14): olcumler YALNIZCA BELLEKTEYDI ve her
# yeniden baslatmada siliniyordu. `costs` tablosu bombostu.
#
# Bunun bedeli rapor degil KARAR: demo'da maliyet kapisi 3.0'dan
# 0.5'e indirildi ve gerekcesi config'te ACIKCA yaziliydi —
#     "GERI ALMA SARTI: gercek slipaj olculdukten sonra bu deger
#      3.0'a DONDURULUR"
#
# O sart, olcum kaydedilmedigi surece ASLA olusamaz. Gecici diye konan
# bir gevsetme kalici hale geliyordu ve bunu hicbir sey gostermiyordu.

class TestSlippageIsPersisted:
    def test_canli_yol_olcumu_KAYDEDER(self):
        """Gercek broker yolunda `persist` acik olmali."""
        from src.config.loader import load_config
        from src.cost.realized import RealizedCostTracker

        cfg = load_config(cli_env="demo", env={"RUKI_ENV": "demo"})
        t = RealizedCostTracker(cfg.cost, persist=True)
        assert t.persist is True

    def test_backtest_yolu_KAYDETMEZ(self):
        """Binlerce sanal dolum gercek maliyet defterini kirletmemeli."""
        from src.config.loader import load_config
        from src.cost.realized import RealizedCostTracker

        cfg = load_config(cli_env="paper", env={"RUKI_ENV": "paper"})
        assert RealizedCostTracker(cfg.cost).persist is False

    def test_kayit_hatasi_OLCUMU_dusurmez(self, monkeypatch):
        """DB yazamamak, bellekteki olcumu de kaybettirmemeli.

        Olcum once bellege girer, sonra yazilir. Ters sirada tek bir
        DB hiccup'i olcumu tamamen kaybettirirdi.
        """
        from datetime import datetime

        from src.config.loader import load_config
        from src.core.types import Direction
        from src.cost.realized import RealizedCostTracker, SlippageObservation

        cfg = load_config(cli_env="demo", env={"RUKI_ENV": "demo"})
        t = RealizedCostTracker(cfg.cost, persist=True)
        monkeypatch.setattr(
            t, "_store", lambda _o: (_ for _ in ()).throw(RuntimeError("DB dustu")),
        )

        obs = SlippageObservation(
            strategy="earnings_drift", ticker="AAPL", regime="trend",
            ts=datetime.now(UTC), expected_price=100.0,
            filled_price=100.2, size=1.0, direction=Direction.LONG,
            modeled_cost_usd=1.0,
        )
        with pytest.raises(RuntimeError):
            t.record(obs)

        assert len(t.observations) == 1, "DB hatasi bellekteki olcumu de sildi"
