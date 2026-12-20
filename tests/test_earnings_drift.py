"""earnings_drift stratejisi ve mekan maliyet profilleri.

Bu strateji SHADOW MODE'dadir: plasebo, maliyet (gercek hisse) ve OOS
kapilarini gecti ama COKLU TEST duzeltmesinde kaldi. Testler o durumun
kod tarafindan da korundugunu dogrular.
"""

from __future__ import annotations

import pandas as pd
import pytest

from src.config.schema import Regime
from src.core.types import Direction, MarketContext
from src.cost.venues import ALPACA_SHARES, CAPITAL_CFD, PROFILES, compare_venues
from src.strategies.earnings_drift import EarningsDrift, EarningsDriftParams
from tests.conftest import MID_SESSION


def _ctx(sue: float | None = 3.0, days: int | None = 1, **overrides) -> MarketContext:
    base = {
        "atr_14": 2.0, "prev_close": 100.0, "rel_volume": 1.5,
        "ema_9": 101.0, "ema_21": 100.0, "ema_50": 99.0, "ema_200": 95.0,
        "rsi_14": 55.0, "adx": 22.0, "ret_20": 0.03, "realized_vol_20": 0.2,
    }
    base.update(overrides)
    extras: dict = {}
    if sue is not None:
        extras["sue"] = sue
    if days is not None:
        extras["days_since_filing"] = days
    return MarketContext(
        ticker="TEST", ts=MID_SESSION, decision=pd.Series(base),
        regime=Regime.TREND, sector="technology", reference_price=100.0,
        extras=extras,
    )


# --- Sinyal uretimi ------------------------------------------------------


def test_yuksek_sue_sinyal_uretir():
    signal = EarningsDrift().evaluate(_ctx(sue=3.0, days=1))
    assert signal is not None
    assert signal.direction is Direction.LONG
    # Sayi degil KURAL: sinyal kendi tutma suresini tasimali.
    # Sure bir olcum sonucudur (5 -> 21, 2026-09-15) ve degisir.
    assert signal.max_holding_days == EarningsDrift().params.holding_days


def test_SUE_YOKSA_sinyal_URETILMEZ():
    """Bolum 10.1: bilinmeyen degiskenle karar verilmez.

    Uydurulmus bir SUE ile olcum yapmak, olculen edge'i anlamsiz kilar.
    """
    assert EarningsDrift().evaluate(_ctx(sue=None)) is None
    assert EarningsDrift().evaluate(_ctx(days=None)) is None


def test_dusuk_sue_sinyal_uretmez():
    assert EarningsDrift().evaluate(_ctx(sue=0.5)) is None


def test_gec_giris_reddedilir():
    """Pencere disi giris REDDEDILMELI — iki uctan da.

    Test once `days=5`'i reddedilmis kabul ediyordu, cunku varsayilan
    2'ydi. Varsayilan olculup 10'a cekilince 5 gecerli bir giris oldu
    ve test kirildi. Kirilan sey davranis degil, testin ezberledigi
    sayiydi.

    Simdi esik parametreden OKUNUR: testin korudugu sey "sinirin
    disinda kalan reddedilir" kuralidir, sinirin nerede oldugu degil.
    Sinirin yeri bir olcum sonucudur ve olcum degistikce degisir;
    kural degismez.
    """
    sinir = EarningsDrift().params.max_days_since_filing
    assert EarningsDrift().evaluate(_ctx(days=sinir + 1)) is None
    assert EarningsDrift().evaluate(_ctx(days=sinir)) is not None
    # Negatif gun = dosyalama HENUZ OLMAMIS. Bu gec giris degil,
    # gelecegi bilmektir ve reddi ayri bir kuraldir.
    assert EarningsDrift().evaluate(_ctx(days=-1)) is None


def test_dusuk_hacim_reddedilir():
    assert EarningsDrift().evaluate(_ctx(rel_volume=0.4)) is None


def test_krizde_calismaz():
    assert Regime.CRISIS not in EarningsDrift().active_regimes()


def test_sure_bazli_cikis_ama_STOP_VAR():
    """Bolum 11.6: sure bazli cikis felaket korumasi yerine GECMEZ."""
    signal = EarningsDrift().evaluate(_ctx())
    assert signal is not None
    assert signal.max_holding_days is not None
    assert signal.stop_price < signal.entry_price, "stopsuz pozisyon yasak"
    assert signal.target_price > signal.entry_price


def test_guven_muhafazakar():
    """Kalibre edilmemis bir sayiyi kaldiraca yaklastirmamak icin
    (Bolum 12.3a) guven tavani dusuk tutulur."""
    strategy = EarningsDrift()
    for sue in (1.5, 3.0, 10.0):
        signal = strategy.evaluate(_ctx(sue=sue))
        if signal:
            assert signal.confidence <= strategy.max_confidence()


def test_surum_shadow_mode():
    """Kapi gecilmeden 1.0.0 surumune cikilmaz."""
    assert EarningsDrift().version().startswith("0."), (
        "coklu test kapisi gecilmeden surum 1.x olamaz"
    )


def test_config_varsayilan_KAPALI():
    """Shadow mode: canliya gitmez (Bolum 4, ikinci altin kural)."""
    from src.config.loader import load_config

    config = load_config(cli_env="paper", env={"RUKI_ENV": "paper"})
    assert "earnings_drift" in config.strategies
    assert not config.strategies["earnings_drift"].enabled


def test_parametre_sayisi_sinirli():
    assert len(EarningsDriftParams().as_dict()) <= 5


# --- Sure bazli cikis motorda calisiyor mu ------------------------------


def test_motor_sinyal_penceresine_uyar():
    """Sinyalin kendi tutma suresi, motorun genel sinirindan ONCE gelir."""
    from src.backtest.engine import BacktestConfig, BacktestEngine, BacktestPosition
    from src.data.calendar import MarketCalendar
    from src.config.loader import load_config
    from src.strategies.base import build_default_registry

    config = load_config(cli_env="paper", env={"RUKI_ENV": "paper"})
    engine = BacktestEngine(
        config, build_default_registry().enabled(config.strategies),
        MarketCalendar("NYSE"), BacktestConfig(max_holding_days=30),
    )
    signal = EarningsDrift().evaluate(_ctx())
    assert signal is not None

    position = BacktestPosition(
        signal=signal, size=1.0, entry_price=100.0, entry_ts=MID_SESSION,
        stop=signal.stop_price, target=signal.target_price, sector=None,
        entry_cost=0.0, spread_cost=0.0, peak_price=100.0,
    )
    bar = pd.Series({"bar_high": 101.0, "bar_low": 99.5, "bar_close": 100.5, "atr_14": 2.0})

    from datetime import timedelta

    # Tutma suresi ICINDE: henuz cikmamali
    sure = EarningsDrift().params.holding_days
    assert engine._try_exit(
        position, bar, MID_SESSION + timedelta(days=int(sure) - 2)
    ) is None
    # Tutma suresi DOLUNCA: sure bazli cikis tetiklenmeli.
    #
    # Motorun genel siniri 30 gun; sinyalin kendi suresi ondan kisa
    # oldugu surece ONCE gelmeli. Test bu ONCELIGI korur, sureyi
    # degil — sure bir olcum sonucudur ve degisir (5 -> 21).
    record = engine._try_exit(
        position, bar, MID_SESSION + timedelta(days=int(sure) + 2)
    )
    assert record is not None and record.exit_reason == "time"


# --- Mekan maliyet profilleri --------------------------------------------


def test_gercek_hisse_finansman_tasimaz():
    """Nakit hesapta long pozisyon gecelik finansman odemez."""
    assert ALPACA_SHARES.financing_annual == 0.0
    assert CAPITAL_CFD.financing_annual > 0.0


def test_cfd_spreadi_daha_genis():
    """Bolum 21.1: CFD'de komisyon yok, broker geliri SPREAD'e gomulu."""
    assert CAPITAL_CFD.spread_pct > ALPACA_SHARES.spread_pct


def test_her_profil_broker_stopu_destekler():
    """Bolum 11.6: stopsuz pozisyon yasak — stop destegi olmayan bir
    mekan profili sisteme giremez."""
    for profile in PROFILES.values():
        assert profile.supports_broker_stops


def test_mekan_karsilastirmasi_orani_hesaplar(config):
    comparisons = compare_venues(0.0088, config.cost, holding_days=5, atr=2.0)
    assert len(comparisons) == len(PROFILES)
    by_venue = {c.profile.venue: c for c in comparisons}
    cfd = by_venue[CAPITAL_CFD.venue]
    shares = by_venue[ALPACA_SHARES.venue]
    assert shares.cost < cfd.cost, "gercek hisse CFD'den ucuz olmali"
    assert shares.ratio > cfd.ratio


def test_slipaj_mekana_gore_dusurulmez(config):
    """Slipaj emir buyuklugu ve likiditeyle ilgilidir; mekana gore keyfi
    dusurulmesi olcumu IYIMSER yapardi."""
    from src.core.types import Direction
    from src.cost.model import CostModel

    costs = []
    for profile in PROFILES.values():
        model = CostModel(profile.to_cost_config(config.cost))
        costs.append(
            model.round_trip(1.0, 100.0, Direction.LONG, atr=2.0, holding_days=5).slippage_usd
        )
    assert len(set(round(c, 9) for c in costs)) == 1, "slipaj mekana gore degismemeli"
