"""Islem goremeyen sembol aday listesini ISGAL ETMEZ.

YAKALANAN KUSUR (2026-09-14, canli demo):
  `require_tradable_epic: true` config'te yaziliydi, `Scanner`'da
  filtre VARDI, `InstrumentMap` bilgiyi TUTUYORDU — ama orkestrator
  `tradable` argumanini scan()'e HIC gecirmiyordu. Filtre olu koddu.

  Olculdu: gunun TEK strateji sinyali O (Realty Income) uzerindeydi.
  O, Capital.com'da islem gormuyor. Sinyal uretildi, strateji ilgisi
  olarak aday listesine SABITLENDI, sonra zincirin sonunda "kotasyon
  inf sn eski" diye elendi.

  Yani gunun tek firsati islem goremeyen bir sembole harcandi ve
  hicbir katman bunu ONCEDEN sylemedi.

TASARIM: yalnizca OGRENILMIS olumsuzluk elenir. "Bilmedigimi ele"
demek, soguk onbellekte HER SEYI elemek ve sistemi tamamen durdurmak
olurdu — bu projenin en pahali ariza turu.
"""

from __future__ import annotations

from src.execution.instrument_map import InstrumentMap


class _Broker:
    """Yalnizca bazi sembolleri tanıyan broker."""

    name = "test"

    def __init__(self, tanidiklar: set[str]) -> None:
        self.tanidiklar = tanidiklar
        self.sorgu_sayisi = 0

    def find_instrument(self, ticker: str):  # noqa: ANN201
        self.sorgu_sayisi += 1
        if ticker not in self.tanidiklar:
            return None

        class _Info:
            epic = ticker
            is_tradable = True
            currency = "USD"
            margin_factor = 20.0
            min_deal_size = 0.1
            deal_size_step = 0.01

        return _Info()


def _map(tanidiklar: set[str]) -> tuple[InstrumentMap, _Broker]:
    broker = _Broker(tanidiklar)
    m = InstrumentMap(broker)
    m._load_from_db = lambda _t: None      # DB onbellegi devre disi
    m._store_in_db = lambda _i: None
    return m, broker


def test_bilinmeyen_sembol_ogrenilince_isaretlenir():
    """ASIL KUSUR: O gibi semboller hic isaretlenmiyordu."""
    m, _ = _map({"AAPL"})

    assert m.resolve("O") is None
    assert "O" in m.known_untradable
    assert "AAPL" not in m.known_untradable


def test_olumsuz_sonuc_ONBELLEKLENIR():
    """Ayni bosuna broker sorgusu her taramada tekrarlanmamali."""
    m, broker = _map({"AAPL"})

    for _ in range(5):
        m.resolve("O")

    assert broker.sorgu_sayisi == 1, (
        f"olumsuz sonuc onbelleklenmedi — {broker.sorgu_sayisi} kez soruldu"
    )


def test_BILINMEYEN_sembol_elenmez():
    """Kritik ayrim: henuz sorulmamis sembol kumede OLMAMALI.

    "Bilmedigimi ele" demek, soguk onbellekte her seyi elemek ve
    sistemi tamamen durdurmak olurdu.
    """
    m, _ = _map({"AAPL", "MSFT"})

    assert m.known_untradable == set(), "hic sorulmadan sembol elendi"


def test_tekrar_islem_gorur_hale_gelirse_ISARET_KALKAR():
    """Broker enstrumani sonradan eklerse sembol geri doner."""
    m, broker = _map(set())

    assert m.resolve("O") is None
    assert "O" in m.known_untradable

    broker.tanidiklar.add("O")
    assert m.resolve("O", refresh=True) is not None
    assert "O" not in m.known_untradable


def test_scanner_islem_goremeyeni_ELER(config):  # noqa: ANN001
    """Tarayici tarafi: `tradable` verilince filtre gercekten calisir."""
    import pandas as pd

    from src.config.schema import Regime
    from src.core.types import MarketContext
    from src.data.scanner import Scanner

    def _ctx(t):  # noqa: ANN001, ANN202
        row = pd.Series({"rel_volume": 3.0, "adx": 50.0, "atr_pct": 0.01,
                         "ret_5": 0.0, "atr_14": 2.0})
        return MarketContext(
            ticker=t, ts=pd.Timestamp("2026-09-14", tz="UTC").to_pydatetime(),
            decision=row, regime=Regime.TREND, reference_price=100.0, extras={},
        )

    contexts = {t: _ctx(t) for t in ("AAPL", "MSFT", "O")}
    secilen = {c.ticker for c in Scanner(config.universe).scan(
        contexts, tradable={"AAPL", "MSFT"},
    )}

    assert "O" not in secilen
    assert {"AAPL", "MSFT"} <= secilen
