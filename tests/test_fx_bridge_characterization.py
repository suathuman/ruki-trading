"""Characterization: FxBridge (hesap -> enstruman kuru) ve FxRates ile birlikte davranisi.

Sabitlenen ilke: BILINMIYORSA ISLEM YOK. Kur alinamazsa `None` doner,
ASLA 1.0 varsayilmaz (CHF/USD'de ~%24 yanlis boyut demek).
"""

from __future__ import annotations

import logging
from datetime import date
from types import SimpleNamespace

import pytest

import src.data.fx as fx_module
from src.data.fx import FxRates
from src.execution.fx_bridge import FxBridge

DAY = date(2026, 9, 7)


class Recorder:
    """Cagri argumanlarini kaydeden saglayici; kurlar (base, quote) -> rate."""

    def __init__(self, table: dict | None = None, default=None) -> None:
        self.table = table or {}
        self.default = default
        self.calls: list[tuple] = []

    def get(self, when, base, quote):  # noqa: ANN001
        self.calls.append((when, base, quote))
        rate = self.table.get((base, quote), self.default)
        return None if rate is None else SimpleNamespace(rate=rate)


# --- Yon: "1 hesap birimi = kac enstruman birimi" ---------------------------


def test_asks_provider_account_as_base_instrument_as_quote():
    p = Recorder({("CHF", "USD"): 1.2357, ("USD", "CHF"): 0.8093})
    assert FxBridge("CHF", p).rate("USD", DAY) == 1.2357
    assert FxBridge("USD", p).rate("CHF", DAY) == 0.8093
    assert p.calls == [(DAY, "CHF", "USD"), (DAY, "USD", "CHF")]


def test_rate_is_returned_verbatim_not_inverted_or_rounded():
    p = Recorder({("CHF", "JPY"): 171.123456789})
    assert FxBridge("CHF", p).rate("JPY", DAY) == 171.123456789


def test_cross_rate_pairs_are_independent_lookups_per_currency():
    p = Recorder({("CHF", "USD"): 1.25, ("CHF", "EUR"): 1.05, ("CHF", "GBP"): 0.9})
    b = FxBridge("CHF", p)
    assert [b.rate(c, DAY) for c in ("USD", "EUR", "GBP")] == [1.25, 1.05, 0.9]
    assert [c[2] for c in p.calls] == ["USD", "EUR", "GBP"]


def test_currency_codes_are_case_insensitive_and_default_to_usd():
    p = Recorder({("CHF", "USD"): 1.2})
    b = FxBridge("chf", p)
    assert b.account_currency == "CHF"
    assert b.rate("usd", DAY) == 1.2
    assert b.rate("", DAY) == 1.2  # bos -> USD
    assert b.rate(None, DAY) == 1.2  # type: ignore[arg-type]
    assert len(p.calls) == 1  # hepsi ayni onbellek anahtari
    assert FxBridge("", p).account_currency == "USD"
    assert FxBridge(None, p).account_currency == "USD"  # type: ignore[arg-type]


def test_same_currency_is_exactly_one_without_provider_call():
    p = Recorder()
    assert FxBridge("CHF", p).rate("chf", DAY) == 1.0
    assert p.calls == []


# --- BILINMIYORSA ISLEM YOK -------------------------------------------------


@pytest.mark.parametrize("bad", [0.0, -1.0, -0.0001])
def test_nonpositive_rate_is_unknown_not_one(bad):
    b = FxBridge("CHF", Recorder(default=bad))
    assert b.rate("USD", DAY) is None
    assert "BILINMIYOR" in b.describe("USD")


def test_unknown_currency_returns_none_never_one():
    b = FxBridge("CHF", Recorder({("CHF", "USD"): 1.2}))
    assert b.rate("XYZ", DAY) is None
    assert b.rate("XYZ", DAY) != 1.0


def test_none_result_is_not_cached_so_next_call_retries():
    p = Recorder(default=None)
    b = FxBridge("CHF", p)
    assert b.rate("USD", DAY) is None
    assert b.rate("USD", DAY) is None
    assert len(p.calls) == 2
    p.default = 1.3  # saglayici duzeldi
    assert b.rate("USD", DAY) == 1.3


def test_provider_exception_returns_none_and_is_not_cached():
    class Flaky:
        n = 0

        def get(self, *a):  # noqa: ANN002
            self.n += 1
            if self.n == 1:
                raise ConnectionError("ag yok")
            return SimpleNamespace(rate=1.1)

    b = FxBridge("CHF", Flaky())
    assert b.rate("USD", DAY) is None
    assert b.rate("USD", DAY) == 1.1


def test_unavailable_warning_logged_once_per_currency(caplog):
    b = FxBridge("CHF", Recorder(default=None))
    with caplog.at_level(logging.WARNING, logger="src.execution.fx_bridge"):
        for _ in range(3):
            b.rate("USD", DAY)
        b.rate("EUR", DAY)
    msgs = [r.getMessage() for r in caplog.records if "ISLEM YAPILMAYACAK" in r.getMessage()]
    assert len(msgs) == 2  # USD bir kez, EUR bir kez


@pytest.mark.xfail(
    strict=True,
    reason="BUG: fx_bridge.py:68 `quote.rate <= 0` is False for NaN, so a NaN rate is "
    "returned (and cached) instead of None; downstream sizing would be NaN. Unreachable via "
    "FxRates unless the JSON contains NaN.",
)
@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_non_finite_rate_must_be_unknown(bad):
    assert FxBridge("CHF", Recorder(default=bad)).rate("USD", DAY) is None


# --- Gunluk onbellek --------------------------------------------------------


def test_cache_is_per_currency_and_per_day():
    p = Recorder(default=1.2)
    b = FxBridge("CHF", p)
    b.rate("USD", DAY)
    b.rate("USD", DAY)
    assert len(p.calls) == 1
    b.rate("USD", date(2026, 9, 8))  # yeni gun -> yeniden
    b.rate("EUR", DAY)  # yeni para birimi -> yeniden
    assert len(p.calls) == 3


def test_default_day_is_today(monkeypatch):
    p = Recorder(default=1.2)
    b = FxBridge("CHF", p)
    b.rate("USD")
    assert p.calls[0][0] == date.today()
    b.rate("USD")
    assert len(p.calls) == 1


def test_describe_formats_four_decimals_uppercase():
    b = FxBridge("CHF", Recorder(default=1.23456789))
    assert b.describe("usd") == "1 CHF = 1.2346 USD"
    assert FxBridge("CHF", Recorder(default=None)).describe("USD") == "CHF->USD: BILINMIYOR"


def test_lazy_default_provider_is_fxrates(monkeypatch):
    created = []

    class StubFx:
        def __init__(self) -> None:
            created.append(self)

        def get(self, when, base, quote):  # noqa: ANN001
            return SimpleNamespace(rate=2.0)

    monkeypatch.setattr(fx_module, "FxRates", StubFx)
    b = FxBridge("CHF")  # provider yok
    assert created == []  # tembel
    assert b.rate("USD", DAY) == 2.0
    b.rate("EUR", DAY)
    assert len(created) == 1  # tek ornek paylasilir


# --- FxRates (gercek) ustunden, sahte HTTP oturumuyla -----------------------


class _Resp:
    def __init__(self, status: int, payload: dict | None = None) -> None:
        self.status_code = status
        self._payload = payload or {}

    def json(self):  # noqa: ANN201
        return self._payload


class _Session:
    def __init__(self, responses: list) -> None:
        self.responses = list(responses)
        self.requests: list[tuple] = []

    def get(self, url, params=None, timeout=None):  # noqa: ANN001, ANN201
        self.requests.append((url, params))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def _rates(session: _Session) -> FxRates:
    fx = FxRates(session=session)
    fx._limiter = SimpleNamespace(acquire=lambda: None)  # uyku yok
    return fx


def test_bridge_over_real_fxrates_weekend_uses_prior_business_day():
    sess = _Session([_Resp(200, {"date": "2026-09-04", "rates": {"USD": 1.2357}})])
    b = FxBridge("CHF", _rates(sess))
    assert b.rate("USD", date(2026, 9, 6)) == 1.2357  # pazar -> cuma kuru
    url, params = sess.requests[0]
    assert url.endswith("/2026-09-06")
    assert params == {"from": "CHF", "to": "USD"}


def test_bridge_over_real_fxrates_falls_back_then_none():
    # Frankfurter 500 -> yedek 200
    sess = _Session([_Resp(500), _Resp(200, {"date": "2026-09-07", "rates": {"JPY": 171.5}})])
    assert FxBridge("CHF", _rates(sess)).rate("JPY", DAY) == 171.5
    assert "exchangerate.host" in sess.requests[1][0]
    assert sess.requests[1][1] == {"base": "CHF", "symbols": "JPY"}
    # ikisi de basarisiz -> None (1.0 DEGIL)
    sess2 = _Session([_Resp(500), _Resp(503)])
    assert FxBridge("CHF", _rates(sess2)).rate("JPY", DAY) is None
    # istisna + eksik kur anahtari
    sess3 = _Session([ConnectionError("x"), _Resp(200, {"rates": {}})])
    assert FxBridge("CHF", _rates(sess3)).rate("JPY", DAY) is None


def test_fxrates_caches_hits_but_not_misses_and_identity_is_one():
    sess = _Session([_Resp(200, {"date": "2026-09-07", "rates": {"USD": 1.2}})])
    fx = _rates(sess)
    a = fx.get(DAY, "CHF", "USD")
    assert fx.get(DAY, "CHF", "USD") is a
    assert len(sess.requests) == 1
    ident = fx.get(DAY, "CHF", "CHF")
    assert ident.rate == 1.0 and ident.is_exact and ident.source == "identity"
    miss = _Session([_Resp(404), _Resp(404), _Resp(404), _Resp(404)])
    fx2 = _rates(miss)
    assert fx2.get(DAY, "CHF", "USD") is None
    assert fx2.get(DAY, "CHF", "USD") is None
    assert len(miss.requests) == 4  # basarisizlik onbelleklenmez


def test_fxrate_exactness_and_convert():
    sess = _Session([_Resp(200, {"date": "2026-09-04", "rates": {"USD": 1.25}})])
    r = _rates(sess).get(date(2026, 9, 6), "CHF", "USD")
    assert not r.is_exact and r.as_of == date(2026, 9, 4)
    assert r.convert(100.0) == 125.0
    assert "en yakin" in str(r)
