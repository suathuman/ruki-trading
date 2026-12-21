"""Characterization tests for src/reflect (attribution, clustering, counterfactual, report, analyzer).

All inputs are synthetic; nothing touches disk, DB or network.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from src.backtest.metrics import TradeRecord
from src.reflect.analyzer import ReflectAnalyzer
from src.reflect.attribution import (
    Attribution,
    PortfolioAttribution,
    attribute_portfolio,
    attribute_trade,
    information_ratio,
)
from src.reflect.clustering import (
    ClusterReport,
    Pattern,
    compare_winners_losers,
    find_patterns,
)
from src.reflect.counterfactual import (
    CounterfactualPath,
    CounterfactualReport,
    CounterfactualResult,
    farther_target,
    hour_filter,
    regime_filter,
    run_all,
    strategy_filter,
    wider_stop,
)
from src.reflect.report import ReflectReport, filter_period, period_bounds
from src.reflect.taxonomy import Classification, ErrorCategory
from src.signals.calibration import CalibrationResult, evaluate_calibration

REF = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)


def trade(pnl=10.0, **kw) -> TradeRecord:
    base = dict(
        ticker="AAPL",
        strategy="s1",
        regime="trend",
        direction="long",
        pnl_usd=pnl,
        entry_price=100.0,
        exit_price=100.0 + pnl / 10,
        size=10.0,
        holding_days=2.0,
        cost_usd=1.0,
        spread_usd=0.5,
        exit_reason="time",
        confidence=0.6,
        opened_at=REF - timedelta(days=2),
        closed_at=REF - timedelta(days=1),
    )
    base.update(kw)
    return TradeRecord(**base)


# ---------------------------------------------------------------- attribution


def test_attribute_trade_components_sum_to_total():
    a = attribute_trade(0.10, market_return=0.04, beta=1.5, sector_return=0.08, holding_days=3)
    assert a.market_component == pytest.approx(0.06)
    assert a.sector_component == pytest.approx(0.02)
    assert a.alpha == pytest.approx(0.02)
    assert a.market_component + a.sector_component + a.alpha == pytest.approx(a.total_return)
    assert a.alpha_share == pytest.approx(0.2)
    assert "beta 1.50" in str(a)


def test_attribute_trade_no_sector_means_zero_sector():
    a = attribute_trade(0.05, 0.02, 1.0)
    assert a.sector_component == 0.0
    assert a.alpha == pytest.approx(0.03)


def test_alpha_share_zero_return_is_zero():
    assert attribute_trade(0.0, 0.0, 1.0).alpha_share == 0.0


def test_portfolio_empty():
    p = attribute_portfolio([])
    assert p.n_trades == 0 and p.alpha_share == 0.0


def test_portfolio_shares_use_absolute_values():
    # +market and -alpha offset in total return but must not cancel in shares.
    a = Attribution(0.0, 0.05, 0.0, -0.05, 1.0, 1.0)
    p = attribute_portfolio([a])
    assert p.market_share == pytest.approx(0.5)
    assert p.alpha_share == pytest.approx(0.5)
    assert p.sector_share == 0.0


def test_portfolio_all_zero_magnitude():
    p = attribute_portfolio([Attribution(0.0, 0.0, 0.0, 0.0, 0.8, 1.0)])
    assert (p.market_share, p.sector_share, p.alpha_share) == (0.0, 0.0, 0.0)
    assert p.mean_beta == pytest.approx(0.8)


@pytest.mark.parametrize(
    ("n", "alpha_share", "total", "needle"),
    [
        (5, 0.9, 0.1, "ornek yetersiz"),
        (30, 0.7, 0.1, "cogunlugu strateji alfasindan"),
        (30, 0.4, 0.1, "karma"),
        (30, 0.1, 0.1, "UYARI"),
        (30, 0.1, -0.1, "negatif"),
    ],
)
def test_verdict_branches(n, alpha_share, total, needle):
    p = PortfolioAttribution(n, total, 0.5, 0.0, alpha_share, 1.0)
    assert needle in p.verdict()
    assert "Alfa ayristirma" in p.render()
    assert p.is_alpha_driven == (alpha_share > 0.5)


def test_information_ratio():
    assert information_ratio([]) == 0.0
    assert information_ratio([0.01]) == 0.0
    assert information_ratio([0.01, 0.01, 0.01]) == 0.0  # zero vol
    ir = information_ratio([0.01, 0.03], periods_per_year=4)
    assert ir == pytest.approx(0.02 / np.std([0.01, 0.03], ddof=1) * 2)


# ---------------------------------------------------------------- clustering


def _frame(n=200, seed=0):
    rng = np.random.RandomState(seed)
    x = rng.uniform(0, 100, n)
    noise = rng.uniform(0, 100, n)
    # losers concentrate where x is low
    loser = (x < 30) & (rng.uniform(0, 1, n) < 0.9) | (rng.uniform(0, 1, n) < 0.1)
    pnl = np.where(loser, -10.0, 10.0)
    return pd.DataFrame({"pnl_usd": pnl, "x": x, "noise": noise})


def test_find_patterns_empty_and_missing_column():
    assert find_patterns(pd.DataFrame()).n_trades == 0
    assert find_patterns(pd.DataFrame({"a": [1]})).patterns == []


def test_find_patterns_no_losers():
    r = find_patterns(pd.DataFrame({"pnl_usd": [1.0] * 20, "x": range(20)}))
    assert r.patterns == [] and r.n_trades == 20
    assert "anlamli oruntu bulunamadi" in r.render()


def test_find_patterns_finds_planted_feature():
    r = find_patterns(_frame(), min_sample=10)
    assert r.patterns
    top = r.patterns[0]
    assert top.conditions[0].startswith("x <")
    assert top.lift > 1.3
    assert top.share_of_losses > 0.5
    # dedupe: no pattern is a superset of an earlier one
    for i, p in enumerate(r.patterns):
        for d in r.patterns[:i]:
            assert not set(d.conditions).issubset(set(p.conditions))
    text = r.render()
    assert "ORUNTU ANALIZI" in text and "izlemede" not in text.split("ornek")[0]


def test_find_patterns_max_patterns_and_sample_gate():
    r = find_patterns(_frame(), min_sample=500)  # nothing can match
    assert r.patterns == []
    r2 = find_patterns(_frame(), min_sample=10, max_patterns=1)
    assert len(r2.patterns) == 1


def test_find_patterns_ignores_nan_and_constant_columns():
    f = _frame()
    f["const"] = 1.0
    f["nan"] = np.nan
    r = find_patterns(f, min_sample=10)
    assert all("const" not in c and "nan" not in c for p in r.patterns for c in p.conditions)


def test_cluster_report_actionable_and_hypotheses():
    big = Pattern(["x < 1"], 40, 30, 100, 50, -120.0)
    small = Pattern(["y > 2"], 12, 9, 100, 50, -30.0)
    rep = ClusterReport([big, small], n_trades=100, min_sample=30)
    assert rep.actionable == [big]
    hyps = rep.hypotheses()
    assert len(hyps) == 1 and hyps[0]["durum"] == "proposed"
    assert hyps[0]["kayip_orani"] == 0.75 and hyps[0]["lift"] == 1.5
    assert "AKSIYON YOK" in rep.render()
    assert "1 oruntu minimum" in rep.render()


def test_pattern_zero_denominators():
    p = Pattern(["a"], 0, 0, 0, 0, 0.0)
    assert (p.loss_rate, p.baseline_loss_rate, p.lift, p.share_of_losses) == (0.0, 0.0, 0.0, 0.0)


def test_compare_winners_losers():
    assert compare_winners_losers(pd.DataFrame()).empty
    assert compare_winners_losers(pd.DataFrame({"pnl_usd": [1.0, 2.0], "x": [1, 2]})).empty
    out = compare_winners_losers(_frame())
    assert set(out["feature"]) == {"x", "noise"}
    assert out.iloc[0]["feature"] == "x"  # strongest separation first
    assert out.iloc[0]["effect_size"] > 0  # winners have higher x


def test_compare_winners_losers_skips_small_groups_and_zero_sd():
    f = pd.DataFrame(
        {"pnl_usd": [1, 1, 1, -1, -1, -1], "c": [5.0] * 6, "few": [1, 2, 3, 4, 5, np.nan]}
    )
    out = compare_winners_losers(f)
    assert out.loc[out.feature == "c", "effect_size"].iloc[0] == 0.0
    f2 = pd.DataFrame({"pnl_usd": [1, 1, 1, -1, -1], "x": [1, 2, 3, 4, 5]})
    assert compare_winners_losers(f2).empty  # only 2 losers


# ---------------------------------------------------------------- counterfactual


def stop_trade(direction="long", entry=100.0, stop=95.0, size=10.0, cost=1.0):
    sign = 1 if direction == "long" else -1
    pnl = (stop - entry) * sign * size - cost
    return trade(
        pnl,
        direction=direction,
        entry_price=entry,
        exit_price=stop,
        size=size,
        cost_usd=cost,
        exit_reason="stop",
    )


def test_wider_stop_long_rescued_and_not_rescued():
    t = stop_trade()
    # widened stop = 95 - 0.5*2 = 94
    rescued = CounterfactualPath(t, mae_price=94.5, mfe_price=108.0, atr_at_entry=2.0)
    r = wider_stop([rescued], 0.5)
    assert r.baseline_pnl == pytest.approx(-51.0)
    assert r.hypothetical_pnl == pytest.approx((108 - 100) * 10 - 1)
    assert r.trades_affected == 1 and r.sample_size == 1
    assert r.name == "stop_0.5atr_genis"

    stopped = CounterfactualPath(t, mae_price=93.0, mfe_price=108.0, atr_at_entry=2.0)
    r2 = wider_stop([stopped], 0.5)
    assert r2.hypothetical_pnl == pytest.approx((94 - 100) * 10 - 1)
    assert r2.improvement_usd < 0


def test_wider_stop_short():
    t = stop_trade("short", entry=100.0, stop=105.0)
    # widened = 105 + 1 = 106
    rescued = CounterfactualPath(t, mae_price=105.5, mfe_price=92.0, atr_at_entry=2.0)
    assert wider_stop([rescued], 0.5).hypothetical_pnl == pytest.approx(80 - 1)
    stopped = CounterfactualPath(t, mae_price=107.0, mfe_price=92.0, atr_at_entry=2.0)
    assert wider_stop([stopped], 0.5).hypothetical_pnl == pytest.approx(-60 - 1)


def test_wider_stop_ignores_non_stop_and_zero_atr():
    t_time = trade(5.0)
    t_stop = stop_trade()
    paths = [
        CounterfactualPath(t_time, 90.0, 120.0, 2.0),
        CounterfactualPath(t_stop, 90.0, 120.0, 0.0),  # zero ATR -> skipped, no div issues
    ]
    r = wider_stop(paths, 1.0)
    assert r.trades_affected == 0
    assert r.hypothetical_pnl == r.baseline_pnl


def test_farther_target_long_and_short():
    t = trade(99.0, exit_price=110.0, exit_reason="target")  # long 100 -> 110
    reached = CounterfactualPath(t, 99.0, 113.0, 2.0)  # farther = 112
    r = farther_target([reached], 1.0)
    assert r.hypothetical_pnl == pytest.approx(12 * 10 - 1)
    missed = CounterfactualPath(t, 99.0, 111.0, 2.0)
    r2 = farther_target([missed], 1.0)
    assert r2.hypothetical_pnl == pytest.approx(-1.0)  # conservative: flat minus cost
    ts = trade(99.0, direction="short", exit_price=90.0, exit_reason="target")
    rs = farther_target([CounterfactualPath(ts, 101.0, 87.0, 2.0)], 1.0)  # farther = 88
    assert rs.hypothetical_pnl == pytest.approx(12 * 10 - 1)
    assert farther_target([CounterfactualPath(trade(), 1, 1, 2.0)]).trades_affected == 0


def test_filters():
    a = trade(
        50.0, regime="trend", strategy="s1", opened_at=datetime(2026, 3, 2, 14, 5, tzinfo=UTC)
    )
    b = trade(
        -30.0, regime="range", strategy="s2", opened_at=datetime(2026, 3, 2, 14, 40, tzinfo=UTC)
    )
    c = trade(-20.0, regime="range", strategy="s2", opened_at=None)
    paths = [CounterfactualPath(x, x.exit_price, x.exit_price, 1.0) for x in (a, b, c)]

    r = regime_filter(paths, {"trend"})
    assert r.hypothetical_pnl == 50.0 and r.baseline_pnl == 0.0 and r.trades_affected == 2
    assert "trend" in r.question

    s = strategy_filter(paths, "s2")
    assert s.hypothetical_pnl == 50.0 and s.name == "s2_kapali"

    h = hour_filter(paths, {14})
    # a and b dropped; c has no opened_at so it is kept
    assert h.hypothetical_pnl == -20.0 and h.trades_affected == 2


def _result(sample=40, base=-10.0, hypo=5.0, bpf=0.8, hpf=1.2):
    return CounterfactualResult("n", "Q?", base, hypo, bpf, hpf, 3, sample)


def test_is_meaningful_gates():
    assert _result().is_meaningful
    assert not _result(sample=29).is_meaningful
    assert not _result(hypo=-10.0 + 1e-7).is_meaningful  # improvement below epsilon
    assert not _result(hpf=0.7).is_meaningful  # PnL up, PF down
    assert _result().as_hypothesis()["kaynak_turu"] == "reflect_counterfactual"
    assert _result(sample=5).as_hypothesis() is None


@pytest.mark.parametrize(
    ("kwargs", "flag"),
    [
        ({}, ""),
        ({"sample": 5}, "ornek yetersiz"),
        ({"hypo": -20.0}, "iyilesme yok"),
        ({"hpf": 0.5}, "PF dusuyor"),
    ],
)
def test_result_render_flags(kwargs, flag):
    out = _result(**kwargs).render()
    assert (flag in out) if flag else ("[" not in out)


def test_run_all_empty_and_populated():
    assert run_all([]).results == []
    paths = [
        CounterfactualPath(trade(i - 2.0, strategy=f"s{i % 2}"), 99, 101, 1.0) for i in range(4)
    ]
    rep = run_all(paths)
    names = [r.name for r in rep.results]
    assert names[:3] == ["stop_0.5atr_genis", "stop_1.0atr_genis", "hedef_1.0atr_uzak"]
    assert "s0_kapali" in names and "s1_kapali" in names and "saat_filtresi" in names
    assert rep.meaningful == []  # n=4 < 30
    assert "anlamli iyilesme adayi yok" in rep.render()


def test_report_with_meaningful_result():
    rep = CounterfactualReport([_result()])
    assert len(rep.meaningful) == 1 and len(rep.hypotheses()) == 1
    assert "1 anlamli iyilesme adayi" in rep.render()


# ---------------------------------------------------------------- report


def _unlocked_calibration() -> CalibrationResult:
    """Informative, well-calibrated predictions: 0.9 -> 90% hits, 0.1 -> 10% hits."""
    preds = [0.9] * 150 + [0.1] * 150
    outs = [1] * 135 + [0] * 15 + [1] * 15 + [0] * 135
    cal = evaluate_calibration(preds, outs, 200)
    assert cal.is_unlocked
    return cal


def test_period_bounds_and_filter():
    s, e = period_bounds(REF, 7)
    assert e == REF and s == REF - timedelta(days=7)
    with pytest.raises(ValueError, match="naive"):
        period_bounds(datetime(2026, 3, 10, 12, 0), 1)
    inside = trade(closed_at=REF - timedelta(days=1))
    edge = trade(closed_at=REF)  # boundary inclusive
    outside = trade(closed_at=REF - timedelta(days=8))
    open_ = trade(closed_at=None)
    assert filter_period([inside, edge, outside, open_], s, e) == [inside, edge]


def test_period_bounds_default_is_now():
    s, e = period_bounds(None, 3)
    assert e - s == timedelta(days=3)


def _rep(trades, **kw):
    base = dict(period_start=REF - timedelta(days=7), period_end=REF, trades=trades)
    base.update(kw)
    return ReflectReport(**base)


def test_report_empty_renders():
    r = _rep([])
    assert (r.wins, r.losses, r.net_pnl, r.net_pnl_pct, r.spread_share_of_pnl) == (
        0,
        0,
        0,
        0.0,
        0.0,
    )
    text = r.render()
    assert "Islem: 0 (0 kazanc, 0 kayip)" in text
    assert "Drawdown: %0.0 (tepede)" in text
    assert "Odenen spread" not in text
    assert "Parametre degisikligi: IZIN YOK" in text
    assert "Aktif hipotez adaylari: 0" in text and "hicbiri" not in text.split("hipotez")[1]
    assert r.to_dict()["calibration"] is None and r.to_dict()["hypotheses"] == []


def test_report_single_trade_numbers():
    r = _rep(
        [trade(40.0, spread_usd=6.0)], equity_start=2000.0, equity_end=2040.0, peak_equity=2040.0
    )
    assert r.net_pnl_pct == pytest.approx(0.02)
    assert r.spread_share_of_pnl == pytest.approx(0.15)
    text = r.render(title="X")
    assert text.startswith("X — 2026-03-10")
    assert "Net PnL: +40.00 $ (%2.0)" in text
    assert "Odenen spread: 6.00 $  ← PnL'in %15'i" in text


def test_report_spread_with_zero_net_pnl_has_no_share():
    r = _rep([trade(5.0, spread_usd=1.0), trade(-5.0, spread_usd=1.0)])
    assert r.net_pnl == 0 and r.spread_share_of_pnl == 0.0
    text = r.render()
    assert "Odenen spread: 2.00 $" in text and "PnL'in %" not in text


def test_report_drawdown():
    assert _rep([], peak_equity=0.0).drawdown_pct == 0.0
    assert _rep([], peak_equity=100.0, equity_end=120.0).drawdown_pct == 0.0
    r = _rep([], peak_equity=2000.0, equity_end=1900.0)
    assert r.drawdown_pct == pytest.approx(0.05)
    assert "Drawdown: %5.0" in r.render() and "tepede" not in r.render()


def test_report_taxonomy_notes_and_e_banner():
    cls = [
        Classification(ErrorCategory.B, "rejim uyumsuz", {}),
        Classification(ErrorCategory.E, "x", {}),
        Classification(ErrorCategory.E, "y", {}),
    ]
    r = _rep([trade(-5.0)] * 3, classifications=cls)
    text = r.render()
    assert "Hata dagilimi: A:0  B:1  C:0  D:0  E:2" in text
    assert "B kategorisindeki kayip: rejim uyumsuz" in text
    assert "ornek 1/30, henuz aksiyon yok" in text
    assert "2 islem E kategorisinde" in text
    many = _rep([], classifications=[Classification(ErrorCategory.C, "r", {})] * 30)
    assert "esik gecildi" in many.render()


def test_report_calibration_and_attribution_sections():
    locked = CalibrationResult(n=47, brier=0.19, brier_baseline=0.25, min_required=200)
    r = _rep([], calibration=locked, attribution=PortfolioAttribution(25, 0.1, 0.8, 0.0, 0.2, 1.0))
    text = r.render()
    assert "Kalibrasyon: Brier 0.19 (n=47)  ← 200'e kadar kaldirac kilitli" in text
    assert "getirinin %80'i piyasa betasi, %20'i strateji" in text
    assert "UYARI: boga piyasasinda" in text
    unlocked = _unlocked_calibration()
    assert "kalibrasyon ispatlandi" in _rep([], calibration=unlocked).render()
    # empty calibration (n == 0, brier NaN) is skipped, not rendered as nan
    nan_cal = CalibrationResult(0, float("nan"), float("nan"))
    assert "Kalibrasyon" not in _rep([], calibration=nan_cal).render()
    assert (
        "Alfa ayristirma"
        not in _rep([], attribution=PortfolioAttribution(0, 0, 0, 0, 0, 0)).render()
    )


def test_report_matrix_and_hypothesis_total():
    matrix = {
        "s1": {"trend": {"profit_factor": 1.5}},
        "s2": {"range": {"profit_factor": 0.7}},
    }
    clusters = ClusterReport([Pattern(["x < 1"], 40, 30, 100, 50, -1.0)], 100, 30)
    r = _rep(
        [],
        strategy_regime_matrix=matrix,
        clusters=clusters,
        counterfactuals=CounterfactualReport([_result()]),
        open_hypotheses=2,
        parameter_change_allowed=True,
        parameter_change_reason="ok",
    )
    text = r.render()
    assert "Strateji x rejim" in text
    row_s1 = next(line for line in text.splitlines() if line.strip().startswith("s1"))
    assert "1.50" in row_s1 and "-" in row_s1  # missing cell rendered as dash
    assert "Aktif hipotez adaylari: 4 (hicbiri esigi gecmedi)" in text
    assert "IZIN VAR — ok" in text
    d = r.to_dict()
    assert len(d["hypotheses"]) == 2


def test_report_to_dict_with_calibration_attribution():
    r = _rep(
        [trade(10.0)],
        equity_start=1000.0,
        equity_end=1010.0,
        peak_equity=1010.0,
        calibration=_unlocked_calibration(),
        attribution=PortfolioAttribution(5, 0.1, 0.5, 0.1, 0.4, 1.0),
    )
    d = r.to_dict()
    assert d["calibration"]["unlocked"] is True
    assert d["attribution"] == {"market_share": 0.5, "alpha_share": 0.4}
    assert d["net_pnl_pct"] == 0.01 and d["wins"] == 1


# ---------------------------------------------------------------- analyzer


@pytest.fixture
def analyzer(config):
    return ReflectAnalyzer(config)


def test_attribute_skips_degenerate_trades_and_handles_short(analyzer):
    good_short = trade(10.0, direction="short", entry_price=100.0, exit_price=95.0)
    zero_entry = trade(1.0, entry_price=0.0)
    zero_size = trade(1.0, size=0)
    p = analyzer.attribute(
        [good_short, zero_entry, zero_size],
        market_returns={"AAPL": -0.02},
        betas={"AAPL": 1.0},
    )
    assert p.n_trades == 1
    assert p.total_return == pytest.approx(0.05)  # short profits when price falls
    assert p.market_share == pytest.approx(0.02 / 0.09)  # |market| / (|market| + |alpha|)


def test_attribute_without_market_data_is_all_alpha(analyzer):
    p = analyzer.attribute([trade(10.0, exit_price=105.0)])
    assert p.alpha_share == pytest.approx(1.0) and p.market_share == 0.0


def test_attribute_empty(analyzer):
    assert analyzer.attribute([]).n_trades == 0


def test_classify_trades_uses_inputs(analyzer):
    trades = [trade(-5.0), trade(-5.0), trade(-5.0), trade(5.0), trade(-5.0, regime="range")]
    out = analyzer.classify_trades(
        trades,
        strategy_regimes={"s1": {"trend"}},
        slippage={1: (10.0, 2.0)},
        partial_fills={0},
        risk_used={2: analyzer.config.risk.risk_per_trade_pct * 2},
    )
    cats = [c.category for c in out]
    assert cats == [
        ErrorCategory.C,
        ErrorCategory.C,
        ErrorCategory.D,
        ErrorCategory.E,
        ErrorCategory.B,
    ]


def test_find_patterns_empty_and_snapshot_features(analyzer):
    assert analyzer.find_patterns([]).patterns == []
    ts = [trade(-5.0 if i < 20 else 5.0, holding_days=float(i)) for i in range(60)]
    snaps = [{"features": {"adx": 10.0 + i, "flag": True, "s": "x"}} for i in range(60)]
    r = analyzer.find_patterns(ts, snaps)
    assert r.n_trades == 60
    conds = [c for p in r.patterns for c in p.conditions]
    assert any(c.startswith("feat_adx") for c in conds)
    assert not any("feat_flag" in c or "feat_s " in c for c in conds)  # bool/str dropped


def test_counterfactuals_without_paths_is_conservative(analyzer):
    assert analyzer.counterfactuals([]).results == []
    ts = [stop_trade() for _ in range(40)]
    rep = analyzer.counterfactuals(ts)
    wider = rep.results[0]
    # exit price is both MAE and MFE -> no fabricated improvement from stop widening
    assert wider.improvement_usd == pytest.approx(0.0)
    assert rep.meaningful == []


def test_analyze_end_to_end_empty(analyzer):
    r = analyzer.analyze([], 1000.0, 1000.0, 1000.0, reference=REF)
    assert r.trades == [] and r.parameter_change_allowed is False
    assert r.parameter_change_reason == "kanit yok"
    assert "Islem: 0" in r.render()


def test_analyze_end_to_end_filters_period_and_never_allows_on_e_only(analyzer):
    ts = [trade(10.0, closed_at=REF - timedelta(days=1)) for _ in range(5)]
    ts += [trade(-10.0, closed_at=REF - timedelta(days=30))]  # out of period
    r = analyzer.analyze(ts, 1000.0, 1050.0, 1050.0, reference=REF, open_hypotheses=1)
    assert len(r.trades) == 5 and r.wins == 5
    assert r.parameter_change_allowed is False
    assert "E kategorisinde" in r.parameter_change_reason
    assert r.calibration.n == 6  # calibration uses all history, not just the period
    assert r.attribution.n_trades == 5
    assert "Aktif hipotez adaylari: 1" in r.render()
    assert r.to_dict()["trades"] == 5


def test_analyze_nan_pnl_does_not_crash(analyzer):
    ts = [trade(float("nan")), trade(-3.0), trade(4.0)]
    r = analyzer.analyze(ts, 1000.0, 1000.0, 1000.0, reference=REF)
    assert math.isnan(r.net_pnl)
    r.render()
