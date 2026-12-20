"""Canli yol sayaclari gun/hafta degisince SIFIRLANMALI (backtest ile ayni anlam).

KUSUR: PaperEngineState.realized_pnl_today/week ve trades_this_week yalnizca
birikiyordu; sifirlama sadece backtest motorundaydi. Yeterli kumulatif
zarar/islemden sonra account_breaches HER sinyali kalici reddederdi.
"""

from __future__ import annotations

from datetime import UTC, datetime

from src.backtest.paper_engine import PaperEngineState


def _state():
    return PaperEngineState(equity=10000.0, peak_equity=10000.0)


def test_gunluk_pnl_ertesi_et_gunu_sifirlanir(config):  # noqa: ANN001
    s = _state()
    d1 = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)  # Pzt
    d2 = datetime(2026, 12, 15, 15, 0, tzinfo=UTC)  # Sal
    s.to_portfolio_state(config, d1)
    s.realized_pnl_today = -300.0
    s.realized_pnl_week = -300.0
    s.trades_this_week = 4
    ps = s.to_portfolio_state(config, d2)
    assert ps.realized_pnl_today == 0.0
    assert ps.realized_pnl_week == -300.0
    assert ps.trades_this_week == 4


def test_haftalik_sayaclar_yeni_iso_haftasi_sifirlanir(config):  # noqa: ANN001
    s = _state()
    s.to_portfolio_state(config, datetime(2026, 12, 18, 15, 0, tzinfo=UTC))  # Cum
    s.realized_pnl_week = -900.0
    s.trades_this_week = 9
    ps = s.to_portfolio_state(config, datetime(2026, 12, 21, 15, 0, tzinfo=UTC))  # Pzt
    assert ps.realized_pnl_week == 0.0
    assert ps.trades_this_week == 0


def test_gun_siniri_ET_dir_UTC_degil(config):  # noqa: ANN001
    s = _state()
    # 23:30 ET ve 00:30 UTC ertesi gun: ET'de ayni gun
    s.to_portfolio_state(config, datetime(2026, 12, 15, 4, 30, tzinfo=UTC))  # 14 Ara 23:30 ET
    s.realized_pnl_today = -50.0
    ps = s.to_portfolio_state(config, datetime(2026, 12, 15, 4, 45, tzinfo=UTC))
    assert ps.realized_pnl_today == -50.0


def test_geriye_giden_zaman_damgasi_sayaclari_silmez(config):  # noqa: ANN001
    """Karisik saatler (at vs now_utc) anahtari ileri-geri cevirmemeli."""
    s = _state()
    s.to_portfolio_state(config, datetime(2026, 12, 15, 15, 0, tzinfo=UTC))
    s.realized_pnl_today = -100.0
    s.realized_pnl_week = -100.0
    s.trades_this_week = 3
    # geriye giden damga: hicbir sey sifirlanmamali
    s.to_portfolio_state(config, datetime(2026, 12, 14, 15, 0, tzinfo=UTC))
    # ve ileri donuste de (anahtar geri cevrilmedigi icin) sifirlama olmamali
    ps = s.to_portfolio_state(config, datetime(2026, 12, 15, 16, 0, tzinfo=UTC))
    assert (ps.realized_pnl_today, ps.realized_pnl_week, ps.trades_this_week) == (-100.0, -100.0, 3)


def test_portfoy_durumu_enstruman_marj_oranini_kullanir(config):  # noqa: ANN001
    """Acik pozisyonun marji default degil, enstrumanin orani ile hesaplanmali."""
    from src.backtest.paper_engine import PaperPosition
    from tests.conftest import make_signal

    sig = make_signal(ticker="BTC", entry=100.0)
    at = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)
    s = _state()
    s.positions["BTC"] = PaperPosition(
        signal=sig, size=1.0, requested_size=1.0, entry_price=100.0, expected_price=100.0,
        entry_ts=at, stop=sig.stop_price, target=sig.target_price, sector=None,
        broker_deal_id="D", entry_cost=0.0, spread_cost=0.0,
    )
    rates = {"BTC": 0.5}
    ps = s.to_portfolio_state(config, at, margin_rate_for=lambda t, d: rates.get(t, d))
    assert ps.positions[0].margin_rate == 0.5
    # Bilinmeyen/verilmeyen: default'a duser.
    ps2 = s.to_portfolio_state(config, at)
    assert ps2.positions[0].margin_rate == config.risk.default_margin_rate
