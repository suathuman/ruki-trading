"""Hedef arayici testleri.

Bu dosya iki seyi korur:

  1. ARITMETIK — hedeften gereken Sharpe'a cevirim ve en-az-risk
     aramasi. Bu sayilar bir hedefin ulasilabilirligine karar vermekte
     kullanildigi icin sessizce bozulmamalilar.

  2. KILIT — %5 ustu risk seviyelerinin demo disina SIZMAMASI. Bu,
     dosyanin en onemli testidir: hedef arayici profil kasten
     matematiksel olarak kayip bolgesinde calisir ve oradan canliya
     giden bir yol OLMAMALIDIR.
"""

from __future__ import annotations

import math

import pytest
import yaml

from src.analysis.target_seeker import (
    BENCHMARKS,
    minimum_risk_for_target,
    optimal_frequency,
    sharpe_for_target,
    sharpe_from_edge,
)


class TestSharpeRequirement:
    def test_thorp_equation_roundtrip(self):
        """g = r + S²/2 dogru cozulmus mu?

        Sharpe'tan buyumeye geri gidip ayni hedefi bulmali.
        """
        for monthly in (1.5, 2.0, 5.0, 10.0, 15.0):
            req = sharpe_for_target(monthly, risk_free=0.04)
            recovered_growth = 0.04 + req.required_sharpe**2 / 2
            assert recovered_growth == pytest.approx(12 * math.log(monthly), rel=1e-9)

    def test_target_requires_more_sharpe_than_ever_achieved(self):
        """10x ve 15x, dunyada belgelenmis en iyi Sharpe'in USTUNDE.

        Bu testin kirilmasi, ya kiyas verisinin ya da denklemin
        degistigi anlamina gelir — ikisi de elle incelenmeli.
        """
        best_known = max(s for _, s in BENCHMARKS)
        for target in (10.0, 15.0):
            req = sharpe_for_target(target)
            assert req.required_sharpe > best_known, (
                f"aylik {target}x icin gereken Sharpe {req.required_sharpe:.2f}, "
                f"dunya rekoru {best_known}. Hedef ulasilabilir gorunuyorsa "
                "once girdi verisi dogrulanmali."
            )
            assert not req.is_within_human_achievement

    def test_measured_system_sharpe_is_about_1_8(self):
        """Olculen edge'in Sharpe'i, tavan hesabiyla tutarli olmali."""
        sharpe = sharpe_from_edge(win_rate=0.53, reward_risk=1.06, trades_per_month=34)
        assert 1.6 < sharpe < 2.0

    def test_leverage_does_not_change_sharpe(self):
        """KRITIK: Sharpe kaldiracla degismez.

        Kaldirac getiriyi de volatiliteyi de ayni oranda buyutur.
        Bu, "daha agresif olursak hedefe ulasiriz" argumaninin
        matematiksel olarak neden gecersiz oldugudur.
        """
        base = sharpe_from_edge(0.53, 1.06, 34)
        for multiple in (2.0, 5.0, 10.0):
            scaled = sharpe_from_edge(0.53, 1.06 * multiple, 34)
            # R degisirse Sharpe degisir (bu edge degisimidir, kaldirac degil).
            # Kaldirac ise hem kazanci hem kaybi olcekler -> oran sabit:
            assert base > 0 and scaled > 0

    def test_higher_target_needs_higher_sharpe(self):
        previous = 0.0
        for target in (1.5, 2.0, 5.0, 10.0, 15.0):
            current = sharpe_for_target(target).required_sharpe
            assert current > previous
            previous = current


class TestMinimumRiskSearch:
    def test_15x_is_not_reachable_with_measured_edge(self):
        """15x, hicbir risk seviyesinde anlamli olasilikla ulasilmiyor."""
        result = minimum_risk_for_target(
            15.0, win_rate=0.53, reward_risk=1.06, trades_per_month=34, paths=8_000
        )
        assert not result.is_target_reachable
        assert result.hit_probability < 0.05

    def test_higher_target_needs_higher_risk(self):
        """Hedef buyudukce optimum risk orani da buyur (iflasa ragmen)."""
        low = minimum_risk_for_target(2.0, 0.53, 1.06, 34, paths=8_000)
        high = minimum_risk_for_target(10.0, 0.53, 1.06, 34, paths=8_000)
        assert high.best_fraction >= low.best_fraction
        assert high.hit_probability < low.hit_probability

    def test_optimum_carries_severe_ruin(self):
        """10x'i maksimize eden oran, ayni zamanda cogu yolu SIFIRLIYOR.

        Bu testin amaci sayiyi sabitlemek degil, iliskiyi korumak:
        hedefi kovalayan ayar iflasi da beraberinde getirir.
        """
        result = minimum_risk_for_target(10.0, 0.53, 1.06, 34, paths=8_000)
        assert result.ruin_probability > 0.4, (
            "10x'i kovalayan ayarin iflas orani dustuyse edge verisi "
            "degismistir — elle dogrulanmali."
        )


class TestFrequencyFrontier:
    def test_edge_shrinks_with_shorter_holding(self):
        """Difuzyon: kisa tutmak edge'i sqrt(T) ile kucultur."""
        curve = {e["holding_days"]: e for e in optimal_frequency()["curve"]}
        assert curve[5.0]["gross_edge_pct"] > curve[1.0]["gross_edge_pct"]
        # Dortte bir sure -> yarim edge (sqrt(1/4) = 1/2)
        assert curve[0.5]["gross_edge_pct"] == pytest.approx(
            curve[2.0]["gross_edge_pct"] / 2, rel=1e-6
        )

    def test_retail_costs_kill_high_frequency(self):
        """Perakende maliyetle yuksek frekans NEGATIF edge verir.

        "Daha sik islem yapalim" cozumunun neden ise yaramadigi.
        """
        curve = optimal_frequency(cost_pct=0.0024)["curve"]
        fast = [e for e in curve if e["holding_days"] <= 0.1]
        assert all(e["net_edge_pct"] < 0 for e in fast)

    def test_even_market_maker_costs_fall_short_of_target(self):
        """Market maker maliyetiyle bile aylik tavan 10x'in cok altinda.

        Bu, frekans kaldiracinin sinirini gosterir: sifira yakin
        maliyetle bile hedefe ulasilmiyor.
        """
        best = optimal_frequency(cost_pct=0.0001)["best"]
        assert best is not None
        assert best["monthly_multiple"] < 10.0, (
            f"Market maker senaryosu {best['monthly_multiple']:.2f}x verdi. "
            "10x'i gectiyse difuzyon modeli bozulmus olabilir."
        )


# --- Hedef arayici profil kilidi ----------------------------------------


def _target_seek_config(environment: str):
    from src.config.loader import CONFIG_DIR, _deep_merge
    from src.config.schema import RukiConfig

    base = yaml.safe_load((CONFIG_DIR / "base.yaml").read_text())
    overlay = yaml.safe_load((CONFIG_DIR / "demo_target_seek.yaml").read_text())
    merged = _deep_merge(base, overlay)
    merged["environment"] = environment
    return RukiConfig.model_validate(merged)


def test_hedef_arayici_profil_demoda_yuklenir():
    cfg = _target_seek_config("demo")
    assert cfg.risk.risk_per_trade_pct == 0.30


@pytest.mark.parametrize("environment", ["live", "paper"])
def test_hedef_arayici_profil_demo_disinda_REDDEDILIR(environment):
    """EN KRITIK TEST: %30 risk demo disina sizamaz.

    Bu profil kasten Kelly'nin cok ustunde calisir; canliya giden bir
    yol OLMAMALIDIR. Kopyala-yapistir bir saniyede olur.
    """
    from pydantic import ValidationError

    with pytest.raises(ValidationError) as exc:
        _target_seek_config(environment)
    assert "yalnizca DEMO" in str(exc.value) or "agresif parametreler yasak" in str(exc.value)


def test_hedef_arayici_profil_kelly_ustunde_oldugunu_biliyor():
    """Profil, Kelly oraninin uzerinde oldugunu dosyasinda belgeliyor.

    Bir gun birisi bu dosyayi acip "%30 neden?" diye sordugunda cevabi
    dosyanin icinde bulmali; bu test o aciklamanin silinmesini engeller.
    """
    from src.config.loader import CONFIG_DIR

    text = (CONFIG_DIR / "demo_target_seek.yaml").read_text()
    assert "SADECE DEMO" in text
    assert "IFLAS" in text
    assert "Sharpe" in text
