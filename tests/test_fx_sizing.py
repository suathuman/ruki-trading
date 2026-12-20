"""Para birimi cevrimi — pozisyon boyutlandirmada.

GERCEK DURUM: demo hesabi CHF, islem gordugumuz hisseler USD fiyatli.
Risk limitleri hesap biriminde ("ozkaynagin %30'u"), stop mesafeleri
enstruman biriminde. Cevirmeden bolmek OLCULEN %23.6 boyut hatasi
demek (1 CHF = 1.2357 USD).

Hata SESSIZDIR: sonuc makul gorunur, kimse "boyut neden yanlis" diye
sormaz. Tek para birimli bir hesapta kod dogru calisir; cok para
birimli hesapta sessizce yanlis calisir.
"""

from __future__ import annotations

from datetime import date

import pytest

from src.config.schema import Regime
from src.core.types import Direction, Rationale, Signal
from src.execution.fx_bridge import FxBridge
from src.risk.sizing import calculate_size
from tests.conftest import MID_SESSION


def _signal(entry: float = 100.0, stop: float = 92.0) -> Signal:
    # SABIT SEANS ANI — `now_utc()` DEGIL.
    #
    # Onceden gercek saat kullaniliyordu ve test yalnizca ABD borsasi
    # ACIKKEN geciyordu: disinda seans blackout'u sinyali BOYUTLANMADAN
    # reddediyor, `decision.size` None kaliyor ve test
    # "'NoneType' object has no attribute 'size'" ile patliyordu.
    #
    # Hata koda degil teste aitti ama kur boyutlandirmasini isaret
    # ettigi icin gercek bir kusur gibi okunuyordu. Paketin geri kalani
    # gibi sabit bir an kullanilir.
    return Signal(
        ticker="AAPL", direction=Direction.LONG, entry_price=entry,
        stop_price=stop, target_price=entry * 1.2, confidence=0.7,
        strategy="test", strategy_version="1.0.0",
        rationale=Rationale("test", "test"), ts=MID_SESSION,
        regime=Regime.TREND,
    )


class _StubQuote:
    def __init__(self, rate: float) -> None:
        self.rate = rate


class _StubProvider:
    """Sabit kur donduren saglayici."""

    def __init__(self, rate: float | None) -> None:
        self._rate = rate
        self.calls = 0

    def get(self, when, base, quote):  # noqa: ANN001
        self.calls += 1
        return _StubQuote(self._rate) if self._rate is not None else None


class TestSizingWithFx:
    def test_same_currency_unchanged(self, config):
        """Ayni para biriminde kur 1.0 ve sonuc degismez."""
        without = calculate_size(_signal(), 2000.0, config.risk)
        with_one = calculate_size(_signal(), 2000.0, config.risk, fx_rate=1.0)
        assert without.size == pytest.approx(with_one.size)

    def test_chf_account_usd_instrument_sizes_larger(self, config):
        """1 CHF > 1 USD oldugundan CHF butce daha cok USD hisse alir.

        Olculen gercek kur: 1 CHF = 1.2357 USD.
        """
        rate = 1.2357
        base = calculate_size(_signal(), 2000.0, config.risk, fx_rate=1.0)
        converted = calculate_size(_signal(), 2000.0, config.risk, fx_rate=rate)
        assert converted.size > base.size
        assert converted.size == pytest.approx(base.size * rate, rel=1e-6)

    def test_measured_error_magnitude(self, config):
        """Duzeltmesiz hata %23-24 mertebesinde olmali."""
        rate = 1.2357
        base = calculate_size(_signal(), 2000.0, config.risk, fx_rate=1.0)
        converted = calculate_size(_signal(), 2000.0, config.risk, fx_rate=rate)
        error = abs(converted.size / base.size - 1)
        assert 0.20 < error < 0.28

    def test_zero_rate_refuses_to_size(self, config):
        """Kur bilinmiyorsa boyut hesaplanmaz — 1.0 varsayilmaz."""
        result = calculate_size(_signal(), 2000.0, config.risk, fx_rate=0.0)
        assert not result.is_viable
        assert "kur" in result.reason.lower()

    def test_negative_rate_refused(self, config):
        assert not calculate_size(_signal(), 2000.0, config.risk, fx_rate=-1.0).is_viable


class TestAccountCurrencyConversion:
    """Risk motoru HESAP biriminde deger gormeli."""

    def test_account_values_convert_back(self, config):
        rate = 1.2357
        size = calculate_size(_signal(), 2000.0, config.risk, fx_rate=rate)
        assert size.is_viable
        # Enstruman biriminde buyuk, hesap biriminde orijinal butce.
        assert size.risk_account == pytest.approx(size.risk_usd / rate)
        assert size.notional_account == pytest.approx(size.notional_usd / rate)
        assert size.margin_required_account == pytest.approx(
            size.margin_required_usd / rate
        )

    def test_risk_budget_respected_in_account_currency(self, config):
        """Riske edilen tutar, HESAP biriminde limiti asmamali.

        Asil kontrol bu: limit ozkaynagin yuzdesi olarak tanimli ve
        ozkaynak hesap biriminde. Enstruman birimindeki rakama bakmak
        limiti kur farki kadar kaydirirdi.
        """
        equity, rate = 2000.0, 1.2357
        size = calculate_size(_signal(), equity, config.risk, fx_rate=rate)
        budget = equity * config.risk.risk_per_trade_pct
        assert size.risk_account <= budget * 1.001

    def test_same_currency_account_equals_instrument(self, config):
        size = calculate_size(_signal(), 2000.0, config.risk, fx_rate=1.0)
        assert size.risk_account == pytest.approx(size.risk_usd)
        assert size.notional_account == pytest.approx(size.notional_usd)


class TestFxBridge:
    def test_same_currency_is_one(self):
        bridge = FxBridge("USD", provider=_StubProvider(None))
        assert bridge.rate("USD") == 1.0

    def test_unknown_rate_returns_none_not_one(self):
        """Kur alinamazsa None — 1.0 DEGIL.

        1.0 varsayip devam etmek, %24 yanlis boyutla islem yapmaktir.
        "Bilmiyorum" durumunda risk almamak varsayilan davranis.
        """
        bridge = FxBridge("CHF", provider=_StubProvider(None))
        assert bridge.rate("USD") is None

    def test_caches_within_day(self):
        """Ayni gun ayni kur icin tekrar ag cagrisi yapilmamali."""
        provider = _StubProvider(1.2357)
        bridge = FxBridge("CHF", provider=provider)
        for _ in range(5):
            bridge.rate("USD", when=date(2026, 9, 7))
        assert provider.calls == 1

    def test_provider_exception_returns_none(self):
        class Boom:
            def get(self, *args):  # noqa: ANN001, ANN002
                raise RuntimeError("ag hatasi")

        assert FxBridge("CHF", provider=Boom()).rate("USD") is None

    def test_describe_readable(self):
        bridge = FxBridge("CHF", provider=_StubProvider(1.2357))
        assert "1 CHF = 1.2357 USD" in bridge.describe("USD")
        unknown = FxBridge("CHF", provider=_StubProvider(None))
        assert "BILINMIYOR" in unknown.describe("USD")


class TestRiskEngineAppliesFx:
    """Brokere giden ASIL boyut risk motorundan cikar.

    YAKALANAN EKSIK DUZELTME: kur cevrimi once yalnizca orkestratordeki
    "gecici" boyuta uygulanmisti. Nihai boyutu ureten risk motoruydu ve
    duzeltme oraya gelmemisti — yani %23.6 hata gercek emir yolunda
    duruyordu.

    Bu, kismi duzeltmelerin neden tehlikeli oldugunun ornegi: sistem
    "duzeltildi" sayiliyordu ve olculen hata yerinde kaliyordu.
    """

    def _engine(self, config):  # noqa: ANN001
        from src.data.calendar import MarketCalendar
        from src.risk.blackout import BlackoutChecker
        from src.risk.engine import RiskEngine
        from src.risk.killswitch import KillSwitch

        return RiskEngine(config, BlackoutChecker(config.blackouts, MarketCalendar()), KillSwitch())

    def _state(self, config):  # noqa: ANN001
        from src.risk.limits import PortfolioState

        return PortfolioState(equity=2000.0, peak_equity=2000.0, positions=[])

    def test_evaluate_accepts_fx_rate(self, config):
        """Imzada fx_rate OLMALI — yoksa cagiran taraf gecemez."""
        import inspect

        signature = inspect.signature(self._engine(config).evaluate)
        assert "fx_rate" in signature.parameters

    def test_fx_rate_changes_final_size(self, config, locked_calibration):
        """Kur, NIHAI boyutu degistirmeli.

        Ayni sinyal iki farkli kurla farkli boyut uretmeli; uretmiyorsa
        kur emir yoluna hic ulasmiyor demektir.
        """
        engine = self._engine(config)
        signal = _signal()

        base = engine.evaluate(
            signal, self._state(config), locked_calibration,
            margin_rate=0.20, min_deal_size=0.01, deal_size_step=0.01,
            at=signal.ts, fx_rate=1.0,
        )
        converted = engine.evaluate(
            signal, self._state(config), locked_calibration,
            margin_rate=0.20, min_deal_size=0.01, deal_size_step=0.01,
            at=signal.ts, fx_rate=1.2323,
        )
        assert base.size.size > 0 and converted.size.size > 0
        assert converted.size.size > base.size.size, (
            "kur nihai boyutu degistirmedi — emir yoluna ulasmiyor"
        )
        assert converted.size.size == pytest.approx(base.size.size * 1.2323, rel=0.02)

    def test_orchestrator_passes_fx_to_risk_engine(self):
        """Orkestrator kuru risk motoruna GECIRMELI."""
        from pathlib import Path

        source = (Path(__file__).resolve().parents[1] / "src" / "orchestrator.py").read_text()
        marker = source.index("self.risk.evaluate(")
        segment = source[marker : marker + 900]
        assert "fx_rate=fx_rate" in segment, (
            "orkestrator risk motoruna kur gecirmiyor; nihai boyut "
            "kursuz hesaplanir ve %23.6 yanlis olur"
        )
