"""Characterization: tax FX provider (src/data/fx.py) and InstrumentMap.

No network: a fake HTTP session replaces requests. Rule under test: an
unknown/failed rate is None (never an invented 1.0); only base == quote is
legitimately 1.0.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from src.data import fx
from src.data.fx import FxRate, FxRates
from src.db.models import Instrument, Symbol
from src.execution.broker_base import InstrumentInfo
from src.execution.instrument_map import CACHE_TTL, InstrumentMap, MappingResult

# ---------------------------------------------------------------- FX


class _Resp:
    def __init__(self, status: int = 200, payload: dict | None = None) -> None:
        self.status_code = status
        self._payload = payload

    def json(self):  # noqa: ANN201
        return self._payload


class _Session:
    """Routes by URL prefix; records calls. Never touches the network."""

    def __init__(self, primary=None, fallback=None, boom_primary=False, boom_fallback=False):  # noqa: ANN001
        self.primary, self.fallback = primary, fallback
        self.boom_primary, self.boom_fallback = boom_primary, boom_fallback
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, params=None, timeout=None):  # noqa: ANN001, ANN201
        self.calls.append((url, params or {}))
        if url.startswith(fx.FRANKFURTER_URL):
            if self.boom_primary:
                raise ConnectionError("down")
            return self.primary or _Resp(500)
        if self.boom_fallback:
            raise ConnectionError("down")
        return self.fallback or _Resp(500)


def _rates(session) -> FxRates:  # noqa: ANN001
    r = FxRates(session=session)
    r._limiter.acquire = lambda: None  # no real sleeping
    return r


D = date(2026, 3, 3)


def test_identity_rate_is_one_without_http():
    s = _Session()
    r = _rates(s).get(D, "CHF", "CHF")
    assert r.rate == 1.0 and r.is_exact and r.source == "identity"
    assert s.calls == []


def test_primary_rate_parsed_and_cached():
    s = _Session(primary=_Resp(200, {"date": "2026-03-03", "rates": {"CHF": 0.79}}))
    p = _rates(s)
    a = p.get(D)
    b = p.get(D)
    assert a.rate == pytest.approx(0.79) and a.source == "frankfurter/ECB"
    assert a is b and len(s.calls) == 1
    assert s.calls[0][1] == {"from": "USD", "to": "CHF"}


def test_weekend_request_flagged_as_not_exact():
    sat = date(2026, 2, 28)
    s = _Session(primary=_Resp(200, {"date": "2026-02-27", "rates": {"CHF": 0.8}}))
    r = _rates(s).get(sat)
    assert not r.is_exact and r.as_of == date(2026, 2, 27) and r.requested_for == sat
    assert "en yakin" in str(r)


def test_str_exact_has_no_nearest_suffix():
    r = FxRate("USD", "CHF", 0.79, D, D, "x")
    assert "en yakin" not in str(r) and "0.79000" in str(r)
    assert r.convert(100) == pytest.approx(79.0)


def test_primary_error_status_falls_back():
    s = _Session(
        primary=_Resp(503), fallback=_Resp(200, {"date": "2026-03-03", "rates": {"CHF": 0.78}})
    )
    r = _rates(s).get(D)
    assert r.source == "exchangerate.host" and r.rate == pytest.approx(0.78)


def test_primary_exception_falls_back():
    s = _Session(boom_primary=True, fallback=_Resp(200, {"rates": {"CHF": 0.78}}))
    r = _rates(s).get(D)
    assert r is not None and r.as_of == D  # missing date -> requested day


@pytest.mark.parametrize("payload", [{"rates": {}}, {"rates": {"CHF": 0}}, {}, {"rates": None}])
def test_unusable_primary_payload_goes_to_fallback_then_none(payload):  # noqa: ANN001
    s = _Session(primary=_Resp(200, payload), fallback=_Resp(404))
    assert _rates(s).get(D) is None


@pytest.mark.parametrize(
    "fallback", [_Resp(200, {"rates": {}}), _Resp(200, {"rates": {"CHF": 0.0}})]
)
def test_fallback_without_quote_is_none_not_one(fallback):  # noqa: ANN001
    s = _Session(primary=_Resp(500), fallback=fallback)
    assert _rates(s).get(D) is None


def test_both_providers_down_returns_none_and_is_not_cached():
    s = _Session(boom_primary=True, boom_fallback=True)
    p = _rates(s)
    assert p.get(D) is None
    assert p._cache == {}


def test_inverse_pair_is_requested_not_inverted_locally():
    s = _Session(primary=_Resp(200, {"date": "2026-03-03", "rates": {"USD": 1.2658}}))
    r = _rates(s).get(D, "CHF", "USD")
    assert r.rate == pytest.approx(1.2658)
    assert s.calls[0][1] == {"from": "CHF", "to": "USD"}


def test_series_identity_covers_every_day_inclusive():
    out = _rates(_Session()).get_series(D, D + timedelta(days=4), "CHF", "CHF")
    assert len(out) == 5 and set(out.values()) == {1.0}


def test_series_parses_and_skips_missing_quote():
    payload = {"rates": {"2026-03-02": {"CHF": 0.8}, "2026-03-03": {"EUR": 0.9}}}
    out = _rates(_Session(primary=_Resp(200, payload))).get_series(D, D)
    assert out == {date(2026, 3, 2): 0.8}


def test_series_failure_modes_return_empty():
    assert _rates(_Session(primary=_Resp(500))).get_series(D, D) == {}
    assert _rates(_Session(boom_primary=True)).get_series(D, D) == {}
    assert _rates(_Session(primary=_Resp(200, None))).get_series(D, D) == {}


def test_http_lazily_builds_requests_session():
    p = FxRates()
    assert p._http() is p._http()  # created once, no request made


def test_rate_for_shortcut_none_and_value(monkeypatch):  # noqa: ANN001
    class _P:
        def __init__(self, r):  # noqa: ANN001
            self.r = r

        def get(self, when, base, quote):  # noqa: ANN001, ANN201
            return self.r

    monkeypatch.setattr(fx, "default_provider", lambda: _P(None))
    assert fx.rate_for(D) is None
    monkeypatch.setattr(fx, "default_provider", lambda: _P(FxRate("USD", "CHF", 0.8, D, D, "x")))
    assert fx.rate_for(D) == 0.8


def test_default_provider_is_singleton():
    fx.default_provider.cache_clear()
    assert fx.default_provider() is fx.default_provider()
    fx.default_provider.cache_clear()


# ---------------------------------------------------------------- InstrumentMap


def _info(ticker="AAPL", margin=0.2, tradable=True, mn=0.1, step=0.01) -> InstrumentInfo:
    return InstrumentInfo(
        epic=f"E.{ticker}",
        ticker=ticker,
        name=f"{ticker} Inc",
        margin_rate=margin,
        min_deal_size=mn,
        deal_size_step=step,
        currency="USD",
        is_tradable=tradable,
    )


class _Broker:
    name = "capital"

    def __init__(self, known: dict[str, InstrumentInfo]) -> None:
        self.known, self.queries = known, []

    def find_instrument(self, ticker):  # noqa: ANN001, ANN201
        self.queries.append(ticker)
        return self.known.get(ticker)


def test_unknown_ticker_margin_rate_is_conservative_default_and_no_lot_limits(db_session):  # noqa: ANN001
    m = InstrumentMap(_Broker({}), session=db_session)
    assert m.margin_rate_for("ZZZ") == 0.20
    assert m.margin_rate_for("ZZZ", default=0.5) == 0.5
    assert m.lot_constraints("ZZZ") == (0.0, 0.0)
    assert m.get("ZZZ") is None


def test_resolve_persists_then_new_map_reads_db_without_broker(db_session):  # noqa: ANN001
    broker = _Broker({"AAPL": _info(margin=0.25, mn=1.0, step=0.5)})
    m1 = InstrumentMap(broker, session=db_session)
    assert m1.resolve("AAPL").epic == "E.AAPL"
    assert broker.queries == ["AAPL"]

    m2 = InstrumentMap(_Broker({}), session=db_session)
    got = m2.get("AAPL")
    assert got is not None and got.margin_rate == 0.25
    assert m2.lot_constraints("AAPL") == (1.0, 0.5)
    assert m2.margin_rate_for("AAPL") == 0.25
    assert m2.epic_for("AAPL") == "E.AAPL"
    assert m2.broker.queries == []


def test_db_cache_expires_after_ttl(db_session):  # noqa: ANN001
    m = InstrumentMap(_Broker({"AAPL": _info()}), session=db_session)
    m.resolve("AAPL")
    row = db_session.query(Instrument).one()
    row.refreshed_at = datetime.now(UTC) - CACHE_TTL - timedelta(minutes=1)
    db_session.flush()
    assert InstrumentMap(_Broker({}), session=db_session).get("AAPL") is None


def test_db_cache_fresh_just_inside_ttl(db_session):  # noqa: ANN001
    InstrumentMap(_Broker({"AAPL": _info()}), session=db_session).resolve("AAPL")
    row = db_session.query(Instrument).one()
    row.refreshed_at = datetime.now(UTC) - CACHE_TTL + timedelta(minutes=5)
    db_session.flush()
    assert InstrumentMap(_Broker({}), session=db_session).get("AAPL") is not None


def test_write_updates_existing_row_instead_of_duplicating(db_session):  # noqa: ANN001
    m = InstrumentMap(_Broker({"AAPL": _info(margin=0.2)}), session=db_session)
    m.resolve("AAPL")
    m.broker.known["AAPL"] = _info(margin=0.5)
    m.resolve("AAPL", refresh=True)
    rows = db_session.query(Instrument).all()
    assert len(rows) == 1 and rows[0].margin_rate == 0.5
    assert db_session.query(Symbol).count() == 1
    assert m.margin_rate_for("AAPL") == 0.5  # memory updated too


def test_negative_cache_skips_broker_until_refresh(db_session):  # noqa: ANN001
    broker = _Broker({})
    m = InstrumentMap(broker, session=db_session)
    assert m.resolve("O") is None and m.resolve("O") is None
    assert broker.queries == ["O"]
    assert m.known_untradable == {"O"}
    broker.known["O"] = _info("O")
    assert m.resolve("O", refresh=True) is not None
    assert m.known_untradable == set()
    assert m.known_untradable is not m._untradable  # defensive copy


def test_resolve_many_and_mapping_result(db_session):  # noqa: ANN001
    broker = _Broker({"A": _info("A"), "B": _info("B", tradable=False)})
    res = InstrumentMap(broker, session=db_session).resolve_many(["A", "B", "C"])
    assert isinstance(res, MappingResult)
    assert set(res.resolved) == {"A", "B"} and res.unresolved == ["C"]
    assert res.tradable == {"A"}  # mapped != tradable
    assert "2 sembol cozuldu" in res.summary() and "1 cozulemedi" in res.summary()


def test_unresolvable_epic_for_returns_none(db_session):  # noqa: ANN001
    assert InstrumentMap(_Broker({}), session=db_session).epic_for("NOPE") is None


def test_own_session_path_swallows_db_errors(monkeypatch):  # noqa: ANN001
    """No injected session: DB failures must not break resolution."""
    import src.execution.instrument_map as im

    def boom():  # noqa: ANN202
        raise RuntimeError("db down")

    monkeypatch.setattr(im, "session_scope", boom)
    m = InstrumentMap(_Broker({"AAPL": _info()}))
    info = m.resolve("AAPL")
    assert info is not None and m.get("AAPL") is info  # memory still works


def test_own_session_path_uses_session_scope(db_engine):  # noqa: ANN001
    """With a real (in-memory) engine the short-lived session writes + reads."""
    m1 = InstrumentMap(_Broker({"AAPL": _info(margin=0.3)}))
    m1.resolve("AAPL")
    m2 = InstrumentMap(_Broker({}))
    got = m2.get("AAPL")
    assert got is not None and got.margin_rate == 0.3
