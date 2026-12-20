"""Olay calismasi ve edge olcumu testleri.

En kritik olan: PLASEBO KONTROLU'nun gercekten calistigi. Plasebo
olmadan, survivorship bias'li bir evrende her "yukselene bin" stratejisi
edge'li gorunur ve sistem kendini kandirir.
"""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from src.analysis.event_study import (
    EventStudyResult,
    EventWindow,
    compute_abnormal_returns,
    conditional_study,
    run_event_study,
    run_placebo_study,
)
from src.data.news.edgar_historical import ITEM_CATALOG, EventCalendar, Filing
from tests.conftest import MID_SESSION


def _series(n: int = 400, drift: float = 0.0005, seed: int = 5) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    prices = 100 * np.exp(np.cumsum(rng.normal(drift, 0.012, n)))
    return pd.DataFrame({
        "ts": [MID_SESSION - timedelta(days=n - i) for i in range(n)],
        "open": prices * 0.999,
        "high": prices * 1.01,
        "low": prices * 0.99,
        "close": prices,
        "volume": rng.integers(1_000_000, 5_000_000, n).astype(float),
    })


# --- EDGAR item kataloğu -------------------------------------------------


def test_item_202_kazanc_olarak_taninir():
    filing = Filing("AAPL", "0000320193", "8-K", date(2026, 1, 27), "acc", items=("2.02", "9.01"))
    assert filing.is_earnings
    assert "2.02" in filing.item_codes
    assert filing.importance == pytest.approx(0.85)


def test_bilinmeyen_item_kodu_elenir():
    filing = Filing("X", "1", "8-K", date(2026, 1, 1), "acc", items=("99.99",))
    assert filing.item_codes == ()
    assert filing.importance == pytest.approx(0.30)


def test_iflas_item_kodu_yuksek_onem_negatif_yon():
    filing = Filing("X", "1", "8-K", date(2026, 1, 1), "acc", items=("1.03",))
    assert filing.importance >= 0.9
    assert filing.direction_hint < -0.5


def test_onem_toplanmaz_maksimum_alinir():
    """Uc rutin item, bir kazanc aciklamasindan onemli olmamali."""
    routine = Filing("X", "1", "8-K", date(2026, 1, 1), "acc", items=("9.01", "5.03", "5.07"))
    earnings = Filing("X", "1", "8-K", date(2026, 1, 1), "acc", items=("2.02",))
    assert routine.importance < earnings.importance


def test_olay_takvimi_kazanc_tarihlerini_ayirir():
    calendar = EventCalendar()
    calendar.add(Filing("AAPL", "1", "8-K", date(2026, 1, 27), "a", items=("2.02",)))
    calendar.add(Filing("AAPL", "1", "8-K", date(2026, 2, 10), "b", items=("5.02",)))
    assert calendar.earnings_dates("AAPL") == {date(2026, 1, 27)}
    assert len(calendar.on("AAPL", date(2026, 2, 10))) == 1


# --- Anormal getiri ------------------------------------------------------


def test_anormal_getiri_beta_duzeltmesi_yapar():
    """Sembol endeksle BIREBIR ayni hareket ediyorsa anormal getiri ~0."""
    benchmark = _series(seed=11)
    identical = benchmark.copy()
    result = compute_abnormal_returns(identical, benchmark)
    assert not result.empty
    assert abs(result["abnormal"].mean()) < 1e-6


def test_anormal_getiri_yetersiz_veride_bos_doner():
    short = _series(n=50)
    assert compute_abnormal_returns(short, _series()).empty


# --- Plasebo kontrolu — EN KRITIK ---------------------------------------


def test_plasebo_gercek_hacim_orani_tasir():
    """Plasebo pencereleri gercek hacim orani tasimazsa, kosullu
    karsilastirma (hareket + hacim) plaseboyu tamamen eler ve karsilastirma
    elmayla armut olur."""
    data = {f"SYM{i}": _series(seed=i) for i in range(5)}
    placebo = run_placebo_study(data, _series(seed=99), n_events_per_symbol=40)
    assert placebo.n > 0
    ratios = {w.volume_ratio for w in placebo.windows}
    assert len(ratios) > 5, "hacim oranlari sabit — plasebo gercek veri tasimiyor"


def test_plasebo_kosullu_filtreden_gecebilir():
    data = {f"SYM{i}": _series(seed=i) for i in range(8)}
    placebo = run_placebo_study(data, _series(seed=99), n_events_per_symbol=100)
    filtered = conditional_study(placebo, min_abs_move=0.01, min_volume_ratio=1.2)
    assert filtered.n > 0, "plasebo kosullu filtreden hic gecmiyor — karsilastirma imkansiz"


def test_yukselen_evrende_plasebo_pozitif_cikar():
    """ISPAT: survivorship bias'li bir evrende rastgele gunler bile
    pozitif surukleme gosterir. Plasebonun varlik sebebi budur."""
    data = {f"SYM{i}": _series(drift=0.002, seed=i) for i in range(10)}
    benchmark = _series(drift=0.0, seed=77)
    placebo = run_placebo_study(data, benchmark, n_events_per_symbol=60)
    assert placebo.drift_stats(20)["mean"] > 0


# --- Olay penceresi ------------------------------------------------------


def test_surukleme_olay_gununu_haric_tutar():
    """t=0 ilk dalgadir; ikinci dalga t+1'den baslar (Bolum 2.1)."""
    returns = np.array([0.0, 0.0, 0.0, 0.0, 0.0, 0.10, 0.01, 0.01, 0.0, 0.0])
    window = EventWindow("X", date(2026, 1, 1), (), returns, pre_days=5, post_days=4, volume_ratio=1.0)
    assert window.event_day_return == pytest.approx(0.10)
    assert window.drift(2) == pytest.approx(0.02)  # olay gunu dahil DEGIL


def test_yon_duzeltilmis_surukleme_isareti():
    down = np.array([0.0] * 5 + [-0.05, -0.01, -0.01, 0.0, 0.0])
    window = EventWindow("X", date(2026, 1, 1), (), down, pre_days=5, post_days=4, volume_ratio=1.0)
    # Olay gunu dususte; sonraki dususler tez ile AYNI yonde -> pozitif
    assert window.signed_drift_5d > 0


def test_kosullu_calisma_filtreler():
    windows = [
        EventWindow("A", date(2026, 1, 1), (), np.array([0.0] * 5 + [0.05] + [0.0] * 20), 5, 20, 3.0),
        EventWindow("B", date(2026, 1, 1), (), np.array([0.0] * 5 + [0.001] + [0.0] * 20), 5, 20, 1.0),
    ]
    study = EventStudyResult(label="test", windows=windows)
    filtered = conditional_study(study, min_abs_move=0.02, min_volume_ratio=2.0)
    assert filtered.n == 1
    assert filtered.windows[0].ticker == "A"


def test_has_drift_yetersiz_ornekte_false():
    study = EventStudyResult(
        label="test",
        windows=[EventWindow("A", date(2026, 1, 1), (), np.array([0.1] * 26), 5, 20, 1.0)] * 5,
    )
    assert not study.has_drift


# --- Edge lab plasebosu --------------------------------------------------


def test_rastgele_giris_plasebosu_calisir(config):
    from src.analysis.edge_lab import measure_random_baseline

    data = {f"SYM{i}": _series(n=350, seed=i) for i in range(6)}
    baseline = measure_random_baseline(data, config.cost, max_bars=30, warmup=250,
                                       entries_per_symbol=15)
    assert baseline.n > 0
    assert baseline.strategy.startswith("RASTGELE")


def test_kesitsel_siralama_kurulur():
    from src.analysis.edge_lab import build_cross_sectional_ranks

    data = {f"SYM{i}": _series(n=300, drift=0.0005 * i, seed=i) for i in range(5)}
    ranks = build_cross_sectional_ranks(data)
    assert len(ranks) == 5
    # Her tarihte siralamalar benzersiz olmali (1..N)
    sample_ts = next(iter(ranks["SYM0"]))
    positions = [ranks[t][sample_ts] for t in ranks if sample_ts in ranks[t]]
    assert len(positions) == len(set(positions))


def test_siralama_yoksa_momentum_sinyal_uretmez():
    """Bolum 10.1: siralama bilinmiyorsa 'karar veremiyorum'."""
    from src.analysis.edge_lab import _rank_extras

    extras = _rank_extras(None, "AAPL", MID_SESSION, 300)
    assert "momentum_rank" not in extras


def test_taban_karsilastirmasi_farki_olcer(config):
    from src.analysis.edge_lab import EdgeReport, TradeOutcome, compare_to_baseline

    def report(name: str, r: float, n: int) -> EdgeReport:
        rep = EdgeReport(strategy=name)
        rng = np.random.default_rng(3)
        rep.outcomes = [
            TradeOutcome("X", name, "trend", "long", 100, 101, 98, 5,
                         float(v), "stop", 0.0)
            for v in rng.normal(r, 1.0, n)
        ]
        return rep

    strong = report("guclu", 0.5, 500)
    weak = report("taban", 0.0, 500)
    text = compare_to_baseline(strong, weak)
    assert "GERCEK EDGE" in text
    assert "edge YOK" in compare_to_baseline(weak, weak)
