"""Tarihsel endeks uyeligi testleri (Bolum 15.2 survivorship).

Bu dosyanin ispatladigi sey: point-in-time evren, dusen sembolleri
GERCEKTEN iceriyor. Icermezse tum survivorship duzeltmesi bir yanilsama
olur ve olcumler sessizce sisirilmis kalir.
"""

from __future__ import annotations

import json
from datetime import date

import pytest

from src.data.index_history import IndexHistory, MembershipSnapshot
from src.data.universe import Universe


@pytest.fixture
def history() -> IndexHistory:
    h = IndexHistory()
    h.add(MembershipSnapshot(date(2021, 1, 1), {"AAA", "BBB", "CCC", "DDD"}))
    h.add(MembershipSnapshot(date(2022, 1, 1), {"AAA", "BBB", "CCC", "EEE"}))  # DDD dustu
    h.add(MembershipSnapshot(date(2023, 1, 1), {"AAA", "CCC", "EEE", "FFF"}))  # BBB dustu
    return h


def test_tum_uyeler_dusenleri_icerir(history):
    """Backtest evreni = HIC uye olmus tum semboller."""
    assert history.all_tickers == {"AAA", "BBB", "CCC", "DDD", "EEE", "FFF"}


def test_dusenler_dogru_tespit_edilir(history):
    """DDD ve BBB bugunku listede yok — survivorship bias'in kaynagi."""
    assert history.dropped == {"BBB", "DDD"}
    assert "DDD" not in history.current


def test_bastan_sona_kalanlar(history):
    assert history.survivors == {"AAA", "CCC"}


def test_point_in_time_uyelik(history):
    """2021'de DDD uyeydi; 2023'te degil. Backtest bunu bilmeli."""
    assert "DDD" in history.members_at(date(2021, 6, 1))
    assert "DDD" not in history.members_at(date(2023, 6, 1))
    assert history.was_member("BBB", date(2022, 6, 1))
    assert not history.was_member("BBB", date(2023, 6, 1))


def test_ilk_snapshottan_once_ilk_liste_donulur(history):
    assert history.members_at(date(2019, 1, 1)) == {"AAA", "BBB", "CCC", "DDD"}


def test_bos_gecmis_cokmez():
    empty = IndexHistory()
    assert empty.all_tickers == set()
    assert empty.members_at(date(2022, 1, 1)) == set()
    assert "bos" in empty.summary()


def test_ozet_bias_buyuklugunu_bildirir(history):
    text = history.summary()
    assert "DUSENLER" in text
    assert "2" in text  # BBB, DDD


# --- Universe entegrasyonu ----------------------------------------------


def test_universe_point_in_time_yuklenir(tmp_path):
    payload = {
        "snapshots": [
            {"as_of": "2021-01-01", "revid": 1, "tickers": ["AAPL", "OLDCO"]},
            {"as_of": "2023-01-01", "revid": 2, "tickers": ["AAPL", "NEWCO"]},
        ]
    }
    path = tmp_path / "hist.json"
    path.write_text(json.dumps(payload))

    universe = Universe.from_index_history(path, sectors_from_yaml=False)
    assert set(universe.tickers) == {"AAPL", "OLDCO", "NEWCO"}
    assert "OLDCO" in universe.tickers, "dusen sembol evrende yok — bias giderilmemis"


def test_universe_gecmis_dosyasi_yoksa_acik_hata(tmp_path):
    with pytest.raises(FileNotFoundError, match="build_index_history"):
        Universe.from_index_history(tmp_path / "yok.json")


def test_gercek_gecmis_dosyasi_dusen_icerir():
    """Gercek `data/sp500_history.json` uzerinde duman testi."""
    from pathlib import Path

    target = Path(__file__).resolve().parents[1] / "data" / "sp500_history.json"
    if not target.exists():
        pytest.skip("endeks gecmisi henuz kurulmamis")

    universe = Universe.from_index_history()
    yaml_universe = Universe.from_yaml()

    # ASIL KORUNAN SEY: point-in-time evren, BUGUN endekste olmayan
    # sembolleri de icermeli. Survivorship yanliligi tam olarak
    # bunlarin eksik olmasindan dogar.
    #
    # Onceki iddia "point-in-time evren yaml'dan BUYUK olmali"ydi ve
    # o, yaml evreninin S&P500'un bir alt kumesi oldugu varsayimina
    # dayaniyordu. 2026-09-14'te evren 195'ten 740'a genisletildi ve
    # varsayim dustu — ama korunan ozellik degismedi.
    dusenler = set(universe.tickers) - set(yaml_universe.tickers)
    assert dusenler, (
        "point-in-time evren yaml'da olmayan hicbir sembol icermiyor — "
        "dusen sirketler kayip, survivorship yanliligi var"
    )
