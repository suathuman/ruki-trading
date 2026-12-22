"""Characterization: guven kalibrasyonu ve kaldirac kilidi (Bolum 12.3a)."""

from __future__ import annotations

import math

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from src.signals.calibration import (
    CalibrationResult,
    ReliabilityBin,
    brier_score,
    confidence_multiplier,
    evaluate_calibration,
    reliability_diagram,
)


def _bin(count=20, pred=0.6, obs=0.6) -> ReliabilityBin:
    return ReliabilityBin(0.5, 0.6, count, pred, obs)


def _result(n=200, brier=0.2, base=0.25, bins=None, min_required=200) -> CalibrationResult:
    return CalibrationResult(n, brier, base, bins if bins is not None else [_bin()], min_required)


# --- brier_score ------------------------------------------------------------


def test_brier_known_values():
    assert brier_score([1.0, 0.0], [1, 0]) == 0.0
    assert brier_score([0.5] * 4, [1, 0, 1, 0]) == 0.25
    assert brier_score([0.0], [1]) == 1.0
    assert brier_score([0.7, 0.2], [1, 0]) == pytest.approx((0.09 + 0.04) / 2)


def test_brier_empty_is_nan_and_validation_errors():
    assert math.isnan(brier_score([], []))
    with pytest.raises(ValueError, match="esit"):
        brier_score([0.5], [1, 0])
    with pytest.raises(ValueError, match="0..1"):
        brier_score([1.01], [1])
    with pytest.raises(ValueError, match="0..1"):
        brier_score([-0.01], [1])
    with pytest.raises(ValueError, match="0 veya 1"):
        brier_score([0.5], [2])
    with pytest.raises(ValueError, match="0 veya 1"):
        brier_score([0.5], [0.5])


def test_brier_prediction_bounds_inclusive():
    assert brier_score([0.0, 1.0], [0, 1]) == 0.0


@settings(max_examples=40, deadline=None)
@given(st.lists(st.tuples(st.floats(0, 1), st.integers(0, 1)), min_size=1, max_size=40))
def test_brier_in_unit_interval(pairs):
    preds, outs = zip(*pairs, strict=True)
    assert 0.0 <= brier_score(list(preds), list(outs)) <= 1.0


# --- reliability_diagram ----------------------------------------------------


def test_reliability_empty_input_gives_no_bins():
    assert reliability_diagram([], []) == []


def test_reliability_bin_edges_left_inclusive_last_right_inclusive():
    bins = reliability_diagram([0.1, 0.0999, 1.0, 0.9], [1, 0, 1, 0], n_bins=10)
    by_lo = {round(b.lower, 1): b for b in bins}
    assert by_lo[0.1].count == 1  # 0.1 tam kenar -> ust kova
    assert by_lo[0.0].count == 1  # 0.0999 alt kovada
    assert by_lo[0.9].count == 2  # 0.9 ve 1.0 (son kova sag-dahil)
    assert sum(b.count for b in bins) == 4


def test_reliability_skips_empty_bins_and_computes_means():
    bins = reliability_diagram([0.62, 0.68, 0.65], [1, 0, 1], n_bins=10)
    assert len(bins) == 1
    b = bins[0]
    assert b.count == 3
    assert b.mean_predicted == pytest.approx(0.65)
    assert b.observed_frequency == pytest.approx(2 / 3)
    assert b.gap == pytest.approx(0.65 - 2 / 3)


@settings(max_examples=30, deadline=None)
@given(st.lists(st.floats(0, 1), min_size=1, max_size=60), st.integers(1, 20))
def test_reliability_counts_cover_every_prediction(preds, n_bins):
    outs = [1] * len(preds)
    bins = reliability_diagram(preds, outs, n_bins=n_bins)
    assert sum(b.count for b in bins) == len(preds)


# --- evaluate_calibration ---------------------------------------------------


def test_evaluate_empty_is_locked_with_nan_scores():
    r = evaluate_calibration([], [])
    assert r.n == 0 and math.isnan(r.brier) and math.isnan(r.brier_baseline)
    assert not r.is_unlocked
    assert r.lock_reason == "kalibrasyon kilitli: 0/200 kapanmis islem"
    assert "KILITLI" in r.summary()


def test_evaluate_baseline_is_always_base_rate_forecaster():
    r = evaluate_calibration([0.9, 0.1, 0.9, 0.1], [1, 0, 0, 1])
    assert r.brier_baseline == 0.25  # taban orani 0.5
    assert r.min_required == 200


def test_constant_outcomes_can_never_unlock():
    """Taban oran 1 (veya 0) iken referans Brier 0 -> `brier >= baseline` -> kilitli."""
    r = evaluate_calibration([0.99] * 300, [1] * 300)
    assert r.brier_baseline == 0.0
    assert r.skill_score == 0.0
    assert not r.is_unlocked
    assert "referans" in r.lock_reason


def test_evaluate_rounds_scores_to_6_places():
    r = evaluate_calibration([1 / 3, 2 / 3, 0.5], [1, 0, 1])
    assert r.brier == round(r.brier, 6)
    assert r.brier_baseline == round(r.brier_baseline, 6)


# --- is_unlocked / lock_reason sinirlari ------------------------------------


def test_unlock_requires_min_n_inclusive():
    assert _result(n=200).is_unlocked
    r = _result(n=199)
    assert not r.is_unlocked
    assert r.lock_reason == "kalibrasyon kilitli: 199/200 kapanmis islem"
    assert _result(n=50, min_required=50).is_unlocked


def test_unlock_requires_strictly_better_than_baseline():
    assert not _result(brier=0.25, base=0.25).is_unlocked  # esit -> kilitli
    assert _result(brier=0.2499, base=0.25).is_unlocked
    r = _result(brier=0.30, base=0.25)
    assert r.lock_reason.startswith("Brier 0.3000 >= referans 0.2500")


def test_overconfidence_limit_is_inclusive_at_0_15():
    ok = _result(bins=[_bin(pred=0.75, obs=0.60)])  # gap 0.15 (float: kontrol)
    gap = ok.bins[0].gap
    assert ok.max_overconfidence == pytest.approx(gap)
    assert (gap <= 0.15) == ok.is_unlocked
    bad = _result(bins=[_bin(pred=0.80, obs=0.60)])  # gap 0.20
    assert not bad.is_unlocked
    assert "asiri guven 0.20 > 0.15" in bad.lock_reason


def test_underconfidence_is_not_penalised_and_small_bins_ignored():
    under = _result(bins=[_bin(pred=0.5, obs=0.9)])
    assert under.max_overconfidence == 0.0
    assert under.is_unlocked
    # <10 gozlemli kova yoksayilir: tek anlamli kova kalmazsa 1.0 (kilit)
    tiny = _result(bins=[_bin(count=9, pred=0.9, obs=0.1)])
    assert tiny.max_overconfidence == 1.0
    assert not tiny.is_unlocked
    mixed = _result(bins=[_bin(count=9, pred=0.9, obs=0.1), _bin(count=10, pred=0.6, obs=0.6)])
    assert mixed.max_overconfidence == 0.0


def test_unlocked_has_no_lock_reason_and_summary_says_open():
    r = _result()
    assert r.lock_reason is None
    assert "ACIK" in r.summary() and "n=200" in r.summary()


def test_skill_score():
    assert _result(brier=0.125, base=0.25).skill_score == pytest.approx(0.5)
    assert _result(brier=0.30, base=0.25).skill_score == pytest.approx(-0.2)
    assert _result(brier=0.1, base=0.0).skill_score == 0.0


# --- confidence_multiplier --------------------------------------------------

BAND = (0.5, 1.5)


@pytest.mark.parametrize("conf", [0.0, 0.3, 0.5, 0.9, 1.0])
def test_locked_calibration_never_touches_leverage(conf):
    assert confidence_multiplier(conf, _result(n=10), BAND) == 1.0
    assert confidence_multiplier(conf, _result(brier=0.3, base=0.25), BAND) == 1.0


@pytest.mark.parametrize(
    ("conf", "expected"),
    [
        (0.5, 1.0),  # notr
        (0.75, 1.25),  # yarim yol
        (1.0, 1.5),  # tavan
        (0.25, 0.75),  # lo + (1-lo) * 0.5
        (0.0, 0.5),  # taban
    ],
)
def test_unlocked_multiplier_mapping(conf, expected):
    assert confidence_multiplier(conf, _result(), BAND) == pytest.approx(expected)


def test_unlocked_multiplier_clamps_above_one():
    assert confidence_multiplier(1.7, _result(), BAND) == pytest.approx(1.5)


@settings(max_examples=40, deadline=None)
@given(st.floats(0, 1))
def test_unlocked_multiplier_stays_inside_band_and_is_monotone(conf):
    lo, hi = BAND
    m = confidence_multiplier(conf, _result(), BAND)
    assert lo - 1e-12 <= m <= hi + 1e-12
    assert confidence_multiplier(min(1.0, conf + 0.01), _result(), BAND) >= m - 1e-12


def test_conftest_fixtures_match_expected_lock_state(locked_calibration, unlocked_calibration):
    assert not locked_calibration.is_unlocked
    assert unlocked_calibration.is_unlocked
    assert confidence_multiplier(0.9, locked_calibration, BAND) == 1.0
    assert confidence_multiplier(0.9, unlocked_calibration, BAND) > 1.0
