"""ShadowStore: gidis-donus, bozuk satir, append-only son-kayit-kazanir."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from src.shadow.recorder import ShadowSignal
from src.shadow.store import ShadowStore

T0 = datetime(2026, 3, 2, 15, tzinfo=UTC)


def _rec(sid="a", strategy="s1", backfill=False, at=T0, days=5.0, version="1"):
    return ShadowSignal(
        signal_id=sid,
        strategy=strategy,
        strategy_version=version,
        ticker="T",
        direction="long",
        recorded_at=at,
        entry_price=100.0,
        stop_price=94.0,
        target_price=115.0,
        confidence=0.6,
        max_holding_days=days,
        regime="trend",
        features={"sue": 2.5},
        neden_calismali="n",
        neden_yanilmis_olurum="y",
        is_backfill=backfill,
    )


@pytest.fixture
def store(tmp_path):
    return ShadowStore(tmp_path / "sub" / "shadow.jsonl")


def test_dizin_olusturulur(tmp_path):
    ShadowStore(tmp_path / "a" / "b" / "s.jsonl")
    assert (tmp_path / "a" / "b").is_dir()


def test_gidis_donus_tum_alanlar(store):
    rec = _rec("rt")
    rec.mature(106.0, "target", at=T0 + timedelta(days=3))
    store.append(rec)
    (loaded,) = store.load()
    assert loaded == rec
    assert loaded.is_matured and loaded.r_multiple == pytest.approx(1.0)
    assert loaded.features == {"sue": 2.5}


def test_unicode_korunur(store):
    rec = _rec("u")
    rec.neden_calismali = "güçlü şirket — öğle"
    store.append(rec)
    assert "güçlü şirket" in store.path.read_text(encoding="utf-8")
    assert store.load()[0].neden_calismali == "güçlü şirket — öğle"


def test_bozuk_ve_bos_satirlar_atlanir_gecerliler_korunur(store):
    store.append(_rec("g1"))
    with store.path.open("a", encoding="utf-8") as fh:
        fh.write("\n   \n{yarim json\n")
    store.append(_rec("g2"))
    assert sorted(s.signal_id for s in store.load()) == ["g1", "g2"]


def test_kesilmis_son_satir_atlanir(store):
    store.append(_rec("g1"))
    line = json.dumps(_rec("g2").as_dict())
    with store.path.open("a", encoding="utf-8") as fh:
        fh.write(line[: len(line) // 2])  # yazma yarida kesildi, sonda \n yok
    assert [s.signal_id for s in store.load()] == ["g1"]


def test_dosya_yoksa_bos(tmp_path):
    s = ShadowStore(tmp_path / "x.jsonl")
    assert s.load() == []
    assert s.stats()["toplam"] == 0
    assert s.existing_ids() == set()


def test_gecerli_json_ama_eksik_alan_atlanmali(store):
    store.append(_rec("g1"))
    with store.path.open("a", encoding="utf-8") as fh:
        fh.write('{"signal_id": "eksik"}\n[1, 2]\n')
    assert [s.signal_id for s in store.load()] == ["g1"]


def test_son_kayit_kazanir_ve_siralama_ilk_gorulene_gore(store):
    store.append(_rec("a"))
    store.append(_rec("b"))
    done = _rec("a")
    done.mature(94.0, "stop")
    store.update(done)
    loaded = store.load()
    assert [s.signal_id for s in loaded] == ["a", "b"]
    assert loaded[0].is_matured and loaded[0].r_multiple == pytest.approx(-1.0)
    assert len(store.path.read_text().splitlines()) == 3  # append-only


def test_append_many_tekrarlari_ve_ic_tekrari_atlar(store):
    store.append(_rec("a"))
    n = store.append_many([_rec("a"), _rec("b"), _rec("b"), _rec("c")])
    assert n == 2
    assert sorted(store.existing_ids()) == ["a", "b", "c"]


def test_pending_olgunlasma_tarihi_dahil(store):
    store.append(_rec("due", days=5.0))  # 2026-03-07
    store.append(_rec("late", days=6.0))  # 2026-03-08
    matured = _rec("done", days=1.0)
    matured.mature(100.0, "time")
    store.append(matured)
    ids = [s.signal_id for s in store.pending(datetime(2026, 3, 7, 0, tzinfo=UTC))]
    assert ids == ["due"]


def test_pending_as_dict_vermezse_bugunu_kullanir(store):
    store.append(_rec("old", at=datetime(2020, 1, 1, tzinfo=UTC)))
    assert [s.signal_id for s in store.pending()] == ["old"]


def test_evaluate_strateji_filtresi_surum_ve_baslangic(store):
    store.append(_rec("a", strategy="s1", version="2"))
    store.append(_rec("b", strategy="s1", version="1", at=T0 - timedelta(days=2)))
    store.append(_rec("c", strategy="s2"))
    ev = store.evaluate("s1")
    assert ev.strategy == "s1"
    assert ev.strategy_version == "1, 2"
    assert ev.started_at == T0 - timedelta(days=2)
    assert ev.pending == 2 and ev.matured == []
    assert store.evaluate().strategy == "tum stratejiler"


def test_evaluate_bos_depo(store):
    ev = store.evaluate("s1")
    assert ev.strategy_version == "-" and ev.started_at is None and ev.pending == 0


def test_evaluate_backfill_sayilir_ama_dislanir_ve_dahil_edilebilir(store):
    live = _rec("l")
    live.mature(106.0, "time")
    bf = _rec("b", backfill=True)
    bf.mature(106.0, "time")
    store.append(live)
    store.append(bf)
    ev = store.evaluate("s1")
    assert len(ev.matured) == 1 and ev.backfill_count == 1
    ev2 = store.evaluate("s1", include_backfill=True)
    assert len(ev2.matured) == 2


def test_stats(store):
    done = _rec("a", strategy="s1")
    done.mature(100.0, "time")
    store.append(done)
    store.append(_rec("b", strategy="s1"))
    store.append(_rec("c", strategy="s2"))
    st = store.stats()
    assert st["toplam"] == 3 and st["olgunlasan"] == 1 and st["bekleyen"] == 2
    assert st["strateji_bazinda"] == {"s1": 2, "s2": 1}
    assert st["dosya"] == str(store.path)


def test_varsayilan_yol_data_altinda():
    from src.shadow.store import DEFAULT_PATH

    assert DEFAULT_PATH.name == "shadow_signals.jsonl" and DEFAULT_PATH.parent.name == "data"
