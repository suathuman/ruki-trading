"""Takip stopu — ILK KEZ CALISTIGINDA sistemi dusurmemeli.

YAKALANAN ARIZA (2026-09-14 17:16, canli demo):
  `_maintain_trailing_stops` ve `_trailed_stop`, `position.stop_price`
  okuyordu. `PaperPosition`in alani `stop` — `stop_price` olan
  `Signal`. Yanlis ad.

  KOD BUGUNE KADAR HIC CALISMADI: acik olan tek strateji
  (earnings_drift) `trail_atr` tanimlamaz, o yuzden dongu her sembolde
  `continue` ediyordu. Yani hata iki gun boyunca kodda oturdu ve
  hicbir test, hicbir log onu gostermedi.

  trend_breakout ilk pozisyonunu acinca yol ilk kez yurudu:
      AttributeError: 'PaperPosition' object has no attribute 'stop_price'
      -> yakalanmamis exception -> KILL SWITCH -> tum sistem durdu.

  Tek bir yanlis alan adi, ilk kullanimda tum sistemi durdurdu.

KURAL: takip stopu, backtest motoruyla AYNI formulu kullanir
(src/backtest/engine.py) ve ASLA geri cekilmez.
"""

from __future__ import annotations

import dataclasses

import pytest

from src.core.types import Direction
from tests.conftest import make_signal


class _Poz:
    """Takip stopu bakiminin gordugu kadariyla pozisyon."""

    def __init__(self, stop: float, direction=Direction.LONG):  # noqa: ANN001
        self.signal = dataclasses.replace(
            make_signal(direction=direction, entry=100.0), trail_atr=2.0,
        )
        self.stop = stop
        self.entry_price = 100.0


@pytest.fixture
def orch(config, calendar):  # noqa: ANN001
    from src.execution.mock_broker import MockBroker, MockMarket
    from src.orchestrator import Orchestrator

    broker = MockBroker(equity=config.capital.initial_equity_usd)
    broker.set_market(MockMarket("AAPL", price=100.0))
    o = Orchestrator(config, broker=broker, calendar=calendar)
    o.broker.connect()
    return o


def test_dogru_alan_adi_okunur(orch):
    """ASIL ARIZA: `stop_price` diye bir alan yok, `stop` var."""
    poz = _Poz(stop=95.0)

    # Patlamamali — arizanin kendisi buydu.
    yeni = orch._trailed_stop(poz, poz.signal, price=110.0, atr=2.0)

    assert yeni == pytest.approx(110.0 - 2.0 * 2.0)


def test_stop_ASLA_geri_cekilmez(orch):
    """Geri cekilebilen bir 'takip' stop, kayip buyudukce riski genisletir."""
    poz = _Poz(stop=106.0)          # zaten yukarida

    yeni = orch._trailed_stop(poz, poz.signal, price=105.0, atr=2.0)

    assert yeni is None, "stop asagi cekildi — risk genisletildi"


def test_short_pozisyonda_asagi_takip_eder(orch):
    """Kisa pozisyonda stop YUKARIDADIR ve asagi iner."""
    poz = _Poz(stop=120.0, direction=Direction.SHORT)

    yeni = orch._trailed_stop(poz, poz.signal, price=100.0, atr=2.0)

    assert yeni == pytest.approx(100.0 + 2.0 * 2.0)
    # Ters yonde ilerleme yok:
    assert orch._trailed_stop(_Poz(stop=104.0, direction=Direction.SHORT),
                              poz.signal, price=110.0, atr=2.0) is None


def test_takip_stopu_olan_pozisyon_bakimi_PATLATMAZ(orch, monkeypatch):
    """Ucdan uca: bakim dongusu takip stoplu pozisyonda calisabilmeli.

    Bu testin varligi kasitli — arizanin bicimi "bir alan adi yanlis"
    degil, "o yol hic yurumemis"ti. Birim testi formulu dogrular; bu
    test YOLUN KENDISININ yurudugunu dogrular.
    """
    from src.utils.timeutils import now_utc

    poz = _Poz(stop=95.0)
    poz.broker_deal_id = "deal-1"
    orch.paper.state.positions["AAPL"] = poz
    monkeypatch.setattr(orch.broker, "update_stop", lambda *_a, **_k: True)

    class _Ctx:
        decision = {"atr_14": 2.0}
        reference_price = 110.0

        def feature(self, _k):  # noqa: ANN001, ANN201
            return 2.0

    monkeypatch.setattr(orch, "_build_context", lambda *_a, **_k: _Ctx())

    orch._maintain_trailing_stops(now_utc())      # patlamamali

    assert poz.stop == pytest.approx(106.0), "stop ilerlemedi"


# ── Reddedilen stop TEKRAR TEKRAR denenmez ──────────────────────────
#
# YAKALANAN ARIZA (2026-09-14 17:25, canli demo):
#   ESTC icin istenen takip stopu 84.6987, giris 84.58 — girisin
#   %0.14 ustunde. Broker minimum stop mesafesi kuraliyla reddetti.
#
#   Sistem ayni degeri HER TIKTE (5 sn) yeniden denedi: dakikada 12
#   bosuna broker cagrisi ve alarm defterine ayni uyari tekrar tekrar.
#
#   Brokerin "hayir"i bir cevaptir; ayni soruyu 12 kez sormak onu
#   cevap saymamaktir.


def test_reddedilen_stop_tekrar_denenmez(orch, monkeypatch):
    """Ayni deger ikinci kez brokere GITMEZ."""
    from src.utils.timeutils import now_utc

    poz = _Poz(stop=95.0)
    poz.broker_deal_id = "deal-1"
    orch.paper.state.positions["AAPL"] = poz

    cagrilar: list[float] = []

    def _red(_deal, stop):  # noqa: ANN001, ANN202
        cagrilar.append(stop)
        return False        # broker REDDEDIYOR

    monkeypatch.setattr(orch.broker, "update_stop", _red)

    class _Ctx:
        decision = {"atr_14": 2.0}
        reference_price = 110.0

        def feature(self, _k):  # noqa: ANN001, ANN201
            return 2.0

    monkeypatch.setattr(orch, "_build_context", lambda *_a, **_k: _Ctx())

    for _ in range(5):
        orch._maintain_trailing_stops(now_utc())

    assert len(cagrilar) == 1, (
        f"reddedilen stop {len(cagrilar)} kez denendi — brokerin cevabi "
        "cevap sayilmiyor"
    )


def test_fiyat_HAREKET_EDINCE_yeniden_denenir(orch, monkeypatch):
    """Hatirlamak, bir daha hic denememek DEGIL.

    Fiyat gercekten ilerlediginde yeni stop farkli olur ve deneme
    kendiliginden yenilenmelidir — aksi halde tek bir red, pozisyonu
    omur boyu korumasiz birakirdi.
    """
    from src.utils.timeutils import now_utc

    poz = _Poz(stop=95.0)
    poz.broker_deal_id = "deal-1"
    orch.paper.state.positions["AAPL"] = poz

    cagrilar: list[float] = []
    monkeypatch.setattr(
        orch.broker, "update_stop",
        lambda _d, stop: (cagrilar.append(stop), False)[1],
    )

    fiyat = [110.0]

    class _Ctx:
        decision = {"atr_14": 2.0}

        @property
        def reference_price(self):  # noqa: ANN201
            return fiyat[0]

        def feature(self, _k):  # noqa: ANN001, ANN201
            return 2.0

    monkeypatch.setattr(orch, "_build_context", lambda *_a, **_k: _Ctx())

    orch._maintain_trailing_stops(now_utc())
    assert len(cagrilar) == 1

    fiyat[0] = 118.0                      # fiyat ANLAMLI olcude ilerledi
    orch._maintain_trailing_stops(now_utc())

    assert len(cagrilar) == 2, "fiyat ilerledi ama yeni stop denenmedi"
    assert cagrilar[1] > cagrilar[0]


def test_kabul_edilince_hatirlama_TEMIZLENIR(orch, monkeypatch):
    """Basarili guncelleme, onceki reddi gecersiz kilar."""
    from src.utils.timeutils import now_utc

    poz = _Poz(stop=95.0)
    poz.broker_deal_id = "deal-1"
    orch.paper.state.positions["AAPL"] = poz
    orch._rejected_stops["AAPL"] = 106.0        # onceki red

    monkeypatch.setattr(orch.broker, "update_stop", lambda *_a, **_k: True)

    class _Ctx:
        decision = {"atr_14": 2.0}
        reference_price = 130.0                 # cok ilerledi

        def feature(self, _k):  # noqa: ANN001, ANN201
            return 2.0

    monkeypatch.setattr(orch, "_build_context", lambda *_a, **_k: _Ctx())
    orch._maintain_trailing_stops(now_utc())

    assert "AAPL" not in orch._rejected_stops
    assert poz.stop == pytest.approx(126.0)
