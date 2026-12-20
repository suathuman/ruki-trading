"""Shadow mode testleri.

En kritik iki sey:
  1. Backfill kayitlari taze orneklemi KIRLETMIYOR
  2. Olgunlastirilmis bir kayit DEGISTIRILEMIYOR (ex-ante disiplini)
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from src.shadow.recorder import ShadowSignal, make_signal_id
from src.shadow.store import ShadowStore
from src.utils.timeutils import UTC
from tests.conftest import MID_SESSION, make_signal


def _record(
    signal_id: str = "abc123",
    r_multiple: float | None = None,
    is_backfill: bool = False,
    recorded_at: datetime | None = None,
) -> ShadowSignal:
    record = ShadowSignal(
        signal_id=signal_id,
        strategy="earnings_drift",
        strategy_version="0.1.0",
        ticker="TEST",
        direction="long",
        recorded_at=recorded_at or MID_SESSION,
        entry_price=100.0,
        stop_price=94.0,
        target_price=115.0,
        confidence=0.6,
        max_holding_days=5.0,
        regime="trend",
        is_backfill=is_backfill,
    )
    if r_multiple is not None:
        record.mature(100.0 + r_multiple * 6.0, "time")
    return record


@pytest.fixture
def store(tmp_path) -> ShadowStore:
    return ShadowStore(tmp_path / "shadow.jsonl")


# --- Kayit disiplini -----------------------------------------------------


def test_olgunlastirma_r_hesaplar():
    record = _record()
    record.mature(106.0, "time")
    assert record.is_matured
    # risk 6.0, kazanc 6.0 -> 1R
    assert record.r_multiple == pytest.approx(1.0)
    assert record.gross_return == pytest.approx(0.06)


def test_olgunlastirilmis_kayit_DEGISTIRILEMEZ():
    """Ex-ante disiplini (Bolum 17.1): sonucu bilerek kaydi degistirmek
    mumkun olmamali."""
    record = _record()
    record.mature(106.0, "time")
    with pytest.raises(ValueError, match="degistirilemez"):
        record.mature(120.0, "target")


def test_ayni_sinyal_iki_kere_kaydedilmez(store):
    assert store.append(_record("dup1"))
    assert not store.append(_record("dup1"))
    assert len(store.load()) == 1


def test_signal_id_deterministik():
    signal = make_signal()
    assert make_signal_id(signal, MID_SESSION) == make_signal_id(signal, MID_SESSION)
    farkli = make_signal_id(signal, MID_SESSION + timedelta(days=1))
    assert farkli != make_signal_id(signal, MID_SESSION)


def test_append_only_guncelleme(store):
    record = _record("upd1")
    store.append(record)
    record.mature(103.0, "time")
    store.update(record)
    # Iki satir yazildi ama SON hali gecerli
    loaded = store.load()
    assert len(loaded) == 1
    assert loaded[0].is_matured


# --- Backfill ayrimi — EN KRITIK ----------------------------------------


def test_backfill_taze_orneklemi_KIRLETMEZ(store):
    """KRITIK: backfill kayitlari, parametrelerin SECILDIGI donemden
    gelir. Degerlendirmeye katilmalari coklu test sorununu cozmus gibi
    gosterir — oysa cozmez."""
    for i in range(50):
        store.append(_record(f"bf{i}", r_multiple=1.0, is_backfill=True))

    evaluation = store.evaluate("earnings_drift", required_sample=10)
    assert evaluation.n == 0, "backfill kayitlari degerlendirmeye girdi"
    assert evaluation.backfill_count == 50
    assert not evaluation.has_enough_sample


def test_canli_kayitlar_sayilir(store):
    for i in range(20):
        store.append(_record(f"bf{i}", r_multiple=5.0, is_backfill=True))
    for i in range(12):
        store.append(_record(f"live{i}", r_multiple=1.0, is_backfill=False))

    evaluation = store.evaluate("earnings_drift", required_sample=10)
    assert evaluation.n == 12
    assert evaluation.backfill_count == 20
    # Backfill'in +5R'si ortalamayi bozmamali
    assert evaluation.expectancy_r == pytest.approx(1.0)


def test_backfill_tani_amacli_gorulebilir(store):
    for i in range(20):
        store.append(_record(f"bf{i}", r_multiple=1.0, is_backfill=True))
    diagnostic = store.evaluate("earnings_drift", required_sample=10, include_backfill=True)
    assert diagnostic.n == 20


def test_rapor_backfilli_ISARETLER(store):
    for i in range(5):
        store.append(_record(f"bf{i}", r_multiple=1.0, is_backfill=True))
    text = store.evaluate("earnings_drift", required_sample=10).render()
    assert "backfill" in text.lower()
    assert "DAHIL DEGIL" in text


# --- Kapi mantigi --------------------------------------------------------


def test_yetersiz_orneklemde_kapi_acilmaz(store):
    for i in range(20):
        store.append(_record(f"s{i}", r_multiple=2.0))
    ok, reason = store.evaluate("earnings_drift", required_sample=100).verdict()
    assert not ok and "yetersiz" in reason


def test_negatif_beklentide_kapi_acilmaz(store):
    for i in range(120):
        store.append(_record(f"s{i}", r_multiple=-0.5))
    ok, reason = store.evaluate("earnings_drift", required_sample=100).verdict()
    assert not ok and "negatif" in reason


def test_zayif_t_istatistiginde_kapi_acilmaz(store):
    """POZITIF beklenti ama YUKSEK varyans: t < 2, kapi acilmamali.

    Veri deterministik kuruluyor — rastgele tohum bazen negatif
    beklenti uretip kapiyi BASKA (yine dogru) bir sebeple reddederdi
    ve test hedefledigi kurali olcmezdi.
    """
    # Ortalama +0.05R, ama +-3R salinim -> t kucuk kalir
    values = []
    for i in range(120):
        values.append(3.05 if i % 2 == 0 else -2.95)
    for i, value in enumerate(values):
        store.append(_record(f"s{i}", r_multiple=value))

    evaluation = store.evaluate("earnings_drift", required_sample=100)
    assert evaluation.expectancy_r > 0, "test kurulumu: beklenti pozitif olmali"
    assert abs(evaluation.t_stat) < 2.0, "test kurulumu: t zayif olmali"

    ok, reason = evaluation.verdict()
    assert not ok
    assert "t=" in reason and "sanstan" in reason


def test_guclu_taze_orneklemde_kapi_acilir(store):
    import random

    rng = random.Random(7)
    for i in range(150):
        store.append(_record(f"s{i}", r_multiple=rng.gauss(0.5, 1.0)))
    ok, reason = store.evaluate("earnings_drift", required_sample=100).verdict()
    assert ok
    assert "DOGRULANDI" in reason


def test_bekleyen_sinyaller_olgunlasma_tarihine_gore(store):
    old = _record("old1", recorded_at=MID_SESSION - timedelta(days=10))
    fresh = _record("new1", recorded_at=MID_SESSION)
    store.append(old)
    store.append(fresh)
    pending = store.pending(MID_SESSION)
    ids = {p.signal_id for p in pending}
    assert "old1" in ids
    assert "new1" not in ids, "henuz olgunlasmamis sinyal islenmeye alindi"


def test_bos_depo_cokmez(store):
    evaluation = store.evaluate("earnings_drift")
    assert evaluation.n == 0
    assert "BEKLIYOR" in evaluation.render()
