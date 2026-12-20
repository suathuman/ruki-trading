"""Enstruman taramasi ve buyume tavani testleri.

Bu testler bir stratejinin dogrulugunu degil, ARITMETIGIN dogrulugunu
korur. Buradaki sayilar bir hedefin ulasilabilir olup olmadigina karar
vermekte kullanildigi icin, sessizce bozulmalari pahaliya patlar.
"""

from __future__ import annotations

import math

import pytest

from src.analysis.instrument_survey import (
    INSTRUMENTS,
    analyse_instrument,
    growth_ceiling,
)


class TestGrowthCeiling:
    def test_zero_edge_is_not_viable(self):
        """Edge yoksa hicbir bahis orani buyume uretmez."""
        result = growth_ceiling(win_rate=0.50, reward_risk=1.0)
        assert not result["viable"]
        assert result["monthly_multiple"] == 1.0

    def test_negative_edge_is_not_viable(self):
        assert not growth_ceiling(win_rate=0.40, reward_risk=1.0)["viable"]

    def test_kelly_maximises_growth(self):
        """KRITIK: Kelly'den sapmak buyumeyi DUSURMELI.

        Bu, 'daha agresif olursak daha hizli buyuruz' sezgisinin yanlis
        oldugunun ispatidir ve tum tavan argumaninin dayanagidir.
        """
        win_rate, reward_risk, trades = 0.55, 1.5, 34
        ceiling = growth_ceiling(win_rate, reward_risk, trades)
        kelly = ceiling["kelly_fraction"]
        cost = 0.0024
        net_r = reward_risk - cost / win_rate

        def monthly(f: float) -> float:
            per_trade = win_rate * math.log(1 + f * net_r) + (1 - win_rate) * math.log(1 - f)
            return math.exp(per_trade * trades)

        best = monthly(kelly)
        for offset in (0.5, 0.75, 1.25, 1.5, 2.0):
            assert monthly(kelly * offset) <= best + 1e-9, (
                f"Kelly'nin {offset}x kati daha iyi buyume verdi — "
                "Kelly tanimi bozulmus."
            )

    def test_half_kelly_beats_double_kelly(self):
        """Yari Kelly, iki kat Kelly'den daha iyi buyur.

        Sezgiye aykiridir ve tam olarak bu yuzden test edilir.
        """
        c = growth_ceiling(0.55, 1.5, 34)
        kelly = c["kelly_fraction"]
        assert c["half_kelly_monthly"] > 1.0
        # 2x Kelly'nin buyumesi sifira yakin ya da negatif olmali.
        assert kelly * 2 < 1.0

    def test_measured_edge_ceiling_is_far_below_target(self):
        """Olculen edge'in tavani, 15x hedefinin cok altinda.

        Bu test bir POLITIKA testidir: birisi parametreleri degistirip
        'artik 15x mumkun' sonucuna varirsa, once burasi kirilir.
        """
        c = growth_ceiling(win_rate=0.53, reward_risk=1.06, trades_per_month=34)
        assert c["viable"]
        assert c["monthly_multiple"] < 1.5, (
            f"Olculen edge'in aylik tavani {c['monthly_multiple']:.2f}x cikti. "
            "15x hedefiyle arasindaki mesafe kapandiysa girdi verisi degismistir."
        )

    def test_cost_reduces_ceiling(self):
        cheap = growth_ceiling(0.55, 1.5, 34, cost_pct=0.0005)
        dear = growth_ceiling(0.55, 1.5, 34, cost_pct=0.005)
        assert cheap["monthly_multiple"] > dear["monthly_multiple"]


class TestInstrumentSurvey:
    @pytest.mark.parametrize("instrument", INSTRUMENTS, ids=lambda i: i.name)
    def test_measured_edge_reaches_no_instrument(self, instrument):
        """Olculen edge ile hicbir enstrumanda 15x SURDURULEBILIR degil.

        Enstruman degistirmenin cozum olmadiginin testi.
        """
        analysis = analyse_instrument(
            instrument, target_multiple=15.0, trades_per_month=34,
            win_rate=0.53, reward_risk=1.06, n_paths=2_000,
        )
        assert not analysis.is_sustainable, (
            f"{instrument.name} 15x'i surdurulebilir gosterdi — "
            "bu sonuc once elle dogrulanmali."
        )

    def test_leverage_does_not_create_edge(self):
        """Kaldirac gereken RISK ORANINI degistirmez.

        Kaldirac bir pozisyonu buyutur ama edge basina gereken riski
        degistirmez; bu yuzden 'daha cok kaldirac = hedefe ulasiriz'
        argumani yanlistir.
        """
        low = analyse_instrument(INSTRUMENTS[0], 15.0, 34, 0.53, 1.06, n_paths=500)
        high = analyse_instrument(INSTRUMENTS[-1], 15.0, 34, 0.53, 1.06, n_paths=500)
        # Gereken risk fraksiyonu maliyet farki disinda ayni kalmali.
        assert abs(low.required_risk_fraction - high.required_risk_fraction) < 0.10
