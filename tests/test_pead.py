"""Kazanc surprizi (SUE) ve PEAD testleri.

Bu dosya iki ciddi hatayi kalici olarak kilitler:
  1. SEC XBRL'de ayni donemin iki kez gorunmesi (mali yil etiketi farkli)
  2. Sinirsiz "sonraki islem gunu" ileri bakisi — fiyat gecmisinden
     onceki tum olaylari serinin ilk gunune esliyordu
"""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from src.analysis.pead import PeadResult, _session_index, run_pead_study
from src.data.fundamentals import (
    SIGMA_FLOOR_ABS,
    SUE_CLIP,
    QuarterlyEps,
    SurpriseBook,
    compute_surprises,
)
from src.utils.timeutils import UTC


def _eps(year: int, quarter: int, value: float, filed_offset: int = 30) -> QuarterlyEps:
    ends = {1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}
    month, day = ends[quarter]
    end = date(year, month, day)
    return QuarterlyEps(
        ticker="TEST", fiscal_year=year, fiscal_period=f"Q{quarter}",
        period_start=end - timedelta(days=90), period_end=end,
        filed=end + timedelta(days=filed_offset), eps=value, form="10-Q",
    )


# --- SUE hesabi ----------------------------------------------------------


def test_sue_mevsimsel_rastgele_yuruyus():
    """surpriz = EPS(q) - EPS(q-4), gecen yilin AYNI ceyregi.

    EPS'ler kasitli olarak DEGISKEN: sabit bir seride tum surprizler 0
    olur, sigma 0'a duser ve sigma tabani her seyi eler — o zaman test
    formulu degil, korumayi olcerdi.
    """
    rng = np.random.default_rng(7)
    records = []
    for year in (2018, 2019, 2020, 2021):
        for quarter in (1, 2, 3, 4):
            records.append(_eps(year, quarter, 1.0 + 0.1 * quarter + rng.normal(0, 0.15)))
    records.append(_eps(2022, 1, 3.0))  # buyuk pozitif surpriz

    surprises = compute_surprises(records, min_history=4)
    assert surprises, "surpriz uretilmedi"

    last = surprises[-1]
    assert last.eps == pytest.approx(3.0)
    assert last.surprise == pytest.approx(3.0 - last.eps_year_ago)
    assert last.sue > 1.0, "buyuk pozitif surpriz yuksek SUE uretmeli"


def test_yil_once_TARIHE_gore_eslesir():
    """Ceyrek atlandiginda 'N kayit geri' aritmetigi YANLIS ceyregi
    eslestirir; eslesme donem sonu TARIHINE gore yapilmali."""
    from src.data.fundamentals import _match_year_ago

    records = [_eps(2020, q, 1.0 + 0.1 * q) for q in (1, 2, 3, 4)]
    records += [_eps(2021, 1, 1.5)]
    # 2021 Q2 KASITLI olarak yok (raporlama bosluğu)
    records += [_eps(2021, 3, 1.7), _eps(2021, 4, 1.9)]

    q1_2021 = records[4]
    matched = _match_year_ago(records, q1_2021)
    assert matched is not None
    assert matched.period_end == date(2020, 3, 31), (
        f"yanlis ceyrek eslesti: {matched.period_end}"
    )

    q3_2021 = records[5]
    matched3 = _match_year_ago(records, q3_2021)
    assert matched3 is not None
    assert matched3.period_end == date(2020, 9, 30)


def test_sifir_sigmada_SUE_patlamaz():
    """KRITIK: cok istikrarli kazancta sigma ~0 olur ve SUE = surpriz/0
    absurt buyur. Olculen artefakt: bir onlugun ortalama SUE'su 315.863."""
    # Tamamen sabit EPS -> tum surprizler 0 -> sigma 0
    records = [_eps(y, q, 1.0) for y in (2018, 2019, 2020, 2021) for q in (1, 2, 3, 4)]
    records.append(_eps(2022, 1, 1.05))  # kucucuk sapma
    surprises = compute_surprises(records, min_history=4)
    for s in surprises:
        assert abs(s.sue) <= SUE_CLIP, f"SUE kirpilmadi: {s.sue}"
        assert np.isfinite(s.sue)


def test_sue_kirpilir():
    records = [_eps(y, q, 1.0 + 0.001 * q) for y in (2018, 2019, 2020, 2021) for q in (1, 2, 3, 4)]
    records.append(_eps(2022, 1, 100.0))  # devasa surpriz
    surprises = compute_surprises(records, min_history=4)
    if surprises:
        assert max(abs(s.sue) for s in surprises) <= SUE_CLIP


def test_sigma_tabani_pozitif():
    assert SIGMA_FLOOR_ABS > 0


def test_yetersiz_gecmiste_surpriz_uretilmez():
    records = [_eps(2021, q, 1.0) for q in (1, 2, 3, 4)]
    assert compute_surprises(records, min_history=6) == []


# --- SurpriseBook --------------------------------------------------------


def test_surprise_book_dosyalama_tarihine_gore_arar():
    records = [_eps(y, q, float(q)) for y in (2019, 2020, 2021, 2022) for q in (1, 2, 3, 4)]
    surprises = compute_surprises(records, min_history=2)
    book = SurpriseBook()
    book.add_many(surprises)
    assert book.stats()["surprizler"] == len(surprises)
    if surprises:
        target = surprises[-1]
        assert book.nearest("TEST", target.filed) is not None
        assert book.nearest("TEST", target.filed + timedelta(days=90)) is None


# --- Sinirli ileri bakis — EN KRITIK -------------------------------------


def test_sinirli_ileri_bakis_hafta_sonunu_gecer():
    index = {date(2026, 3, 2): 10, date(2026, 3, 3): 11}
    # 2026-02-28 Cumartesi -> 2 gun sonra Pazartesi
    assert _session_index(index, date(2026, 2, 28)) == 10


def test_sinirsiz_ileri_bakis_YAPILMAZ():
    """KRITIK HATA KILIDI.

    Fiyat gecmisinden ONCEKI bir olay, serinin ILK gunune eslenmemeli.
    Bu hata 2012-2020 arasi binlerce dosyalamayi 2020 Eylul'undeki
    birkac gune yigmis ve sahte bir '+%2 surukleme' uretmisti.
    """
    index = {date(2026, 3, 2): 0, date(2026, 3, 3): 1}
    assert _session_index(index, date(2012, 5, 1)) is None, (
        "fiyat gecmisi disindaki olay serinin basina eslendi — sahte surukleme uretir"
    )


def test_uzak_gelecek_de_eslenmez():
    index = {date(2026, 3, 2): 0}
    assert _session_index(index, date(2026, 12, 1)) is None


# --- PEAD sonuclari ------------------------------------------------------


def _price_frame(n: int = 400, seed: int = 3) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    closes = 100 * np.exp(np.cumsum(rng.normal(0.0002, 0.011, n)))
    base = pd.Timestamp("2024-01-01", tz=UTC)
    return pd.DataFrame({
        "ts": [base + pd.Timedelta(days=i) for i in range(n)],
        "open": closes * 0.999, "high": closes * 1.01,
        "low": closes * 0.99, "close": closes,
        "volume": rng.integers(1_000_000, 5_000_000, n).astype(float),
    })


def test_pead_bos_veride_cokmez():
    result = run_pead_study([], {}, _price_frame())
    assert result.n == 0
    assert "gozlem yok" in result.render()


def test_long_short_yetersiz_onlukte_sifir():
    result = PeadResult()
    assert result.long_short("car_5")["t"] == 0.0


def test_monotonluk_hesaplanir():
    from src.analysis.pead import DecileResult

    result = PeadResult()
    for i in range(1, 11):
        stat = {"mean": 0.001 * i, "t": 2.0, "hit": 0.5, "n": 100}
        result.deciles.append(DecileResult(i, 100, float(i), stat, stat, stat))
    rho, p = result.monotonicity()
    assert rho > 0.9 and p < 0.01
    assert result.is_monotonic


def test_monoton_olmayan_dagilim_yakalanir():
    from src.analysis.pead import DecileResult

    result = PeadResult()
    rng = np.random.default_rng(1)
    for i in range(1, 11):
        stat = {"mean": float(rng.normal(0, 0.01)), "t": 0.5, "hit": 0.5, "n": 100}
        result.deciles.append(DecileResult(i, 100, float(i), stat, stat, stat))
    assert not result.is_monotonic
