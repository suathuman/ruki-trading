"""LOOK-AHEAD BIAS TESTLERI (Bolum 15.2).

  "Her gostergede shift(1) disiplini. MUM KAPANMADAN KAPANIS KULLANILMAZ."

Look-ahead bias, backtest'in yalan soylemesinin EN YAYGIN sebebidir ve
en sinsi olanidir: kod calisir, sonuclar harika gorunur, hicbir hata
mesaji cikmaz. Bu yuzden bir konvansiyon degil, TESTLE ZORLANAN bir
sozlesme olarak ele aliniyor.

Test yontemi: SON mumu manipule et. Karar cercevesinin son satiri
degisiyorsa, o cerceve gelecegi goruyor demektir.
"""

from __future__ import annotations

from datetime import timedelta

import numpy as np
import pandas as pd
import pytest

from src.features.indicators import compute_all, decision_frame, donchian
from src.features.structure import confirmed_swings, find_swings
from tests.conftest import MID_SESSION


@pytest.fixture
def frame() -> pd.DataFrame:
    """Gercekci gurultulu seri (deterministik)."""
    rng = np.random.default_rng(17)
    n = 400
    prices = 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.013, n)))
    rows = []
    for i, close in enumerate(prices):
        spread = abs(rng.normal(0, 0.008)) * close
        rows.append({
            "ts": MID_SESSION - timedelta(days=n - i),
            "open": close * (1 + rng.normal(0, 0.004)),
            "high": close + spread,
            "low": close - spread,
            "close": close,
            "volume": float(rng.integers(500_000, 5_000_000)),
        })
    return pd.DataFrame(rows)


def test_karar_cercevesi_son_mumu_gormez(frame):
    """ANA ISPAT: son mum degistiginde karar cercevesinin son satiri
    DEGISMEZ. Degisiyorsa strateji, karar aninda bilemeyecegi bir bilgiyi
    kullaniyor demektir."""
    ignore = {"open", "ts"}  # `open` karar aninda bilinir, `ts` etiket
    before = decision_frame(frame).drop(columns=ignore).iloc[-1]

    tampered = frame.copy()
    last = tampered.index[-1]
    tampered.loc[last, "close"] *= 2.0
    tampered.loc[last, "high"] *= 2.0
    tampered.loc[last, "low"] *= 0.5
    tampered.loc[last, "volume"] *= 10

    after = decision_frame(tampered).drop(columns=ignore).iloc[-1]
    pd.testing.assert_series_equal(before, after, check_names=False)


def test_ham_gostergeler_son_mumu_GORUR(frame):
    """Kontrol testi: ham gostergeler son mumdan ETKILENMELIDIR.

    Bu test gecmezse, yukaridaki test yanlis sebeple geciyor demektir
    (ornegin gostergeler hep NaN donuyor olabilir).
    """
    before = compute_all(frame)["rsi_14"].iloc[-1]
    tampered = frame.copy()
    tampered.loc[tampered.index[-1], "close"] *= 2.0
    after = compute_all(tampered)["rsi_14"].iloc[-1]
    assert before != after, "ham gostergeler son mumdan etkilenmiyor — test anlamsiz"


def test_donchian_mevcut_mumu_haric_tutar(frame):
    """Kirilim seviyesi MEVCUT mumu icermez.

    Icerse "bugunku tepe bugun kirildi" tanimi geregi hep dogru olurdu
    ve backtest sahte kirilimlar uretirdi.
    """
    channel = donchian(frame, period=20)
    for i in range(25, len(frame)):
        window_high = frame["high"].iloc[i - 20 : i].max()
        assert channel["dc_upper"].iloc[i] == pytest.approx(window_high), (
            f"{i}. mumda dc_upper mevcut mumu iceriyor"
        )


def test_swing_noktalari_teyit_bekler(frame):
    """Bir swing, sagindaki teyit mumlari tamamlanmadan BILINEMEZ."""
    right = 3
    for as_of in (100, 200, 350):
        confirmed = confirmed_swings(frame, as_of=as_of, right=right)
        assert all(s.index + right <= as_of for s in confirmed), (
            "teyit edilmemis swing noktasi karar aninda gorunuyor"
        )
    # Kontrol: teyit sarti olmadan daha fazla swing gorunur.
    all_swings = [s for s in find_swings(frame, right=right) if s.index <= 200]
    confirmed_200 = confirmed_swings(frame, as_of=200, right=right)
    assert len(all_swings) >= len(confirmed_200)


def test_karar_cercevesi_ilk_satirlari_nan(frame):
    """Isinma donemi: yeterli gecmis olmadan gosterge uretilmez."""
    decision = decision_frame(frame)
    assert pd.isna(decision["ema_200"].iloc[100]), "200 EMA 100. mumda deger uretmis"
    assert pd.isna(decision["atr_14"].iloc[0])


def test_strateji_yalnizca_karar_cercevesini_gorur():
    """Sozlesme testi: `MarketContext.decision` shift(1) uygulanmis satirdir.

    Stratejiler ham mumlara erisemez; `MarketContext` API'si buna izin
    vermez. `history` alani yalnizca yapi analizi icindir ve strateji
    kodunda kullanilmaz.
    """
    from src.core.types import MarketContext

    fields = MarketContext.__dataclass_fields__
    assert "decision" in fields
    # Ham OHLCV alanlari MarketContext'te YOK — tip duzeyinde koruma.
    for forbidden in ("close", "high", "low", "volume", "candles", "bars"):
        assert forbidden not in fields, f"MarketContext ham veri alani iceriyor: {forbidden}"
