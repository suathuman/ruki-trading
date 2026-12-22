"""Characterization tests: src/reflect/snapshot.py and src/reflect/rationale.py."""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime, timedelta, timezone

import pandas as pd
import pytest

from src.config.schema import Regime
from src.core.types import MarketContext
from src.reflect.rationale import (
    RationaleTamperError,
    SealedRationale,
    _compute_seal,
    seal_rationale,
)
from src.reflect.snapshot import FEATURE_KEYS, FeatureSnapshot, capture_snapshot, snapshot_to_frame
from src.risk.engine import RiskDecision
from src.risk.limits import OpenPosition, PortfolioState
from tests.conftest import MID_SESSION, make_signal

AT = datetime(2026, 3, 9, 14, 30, tzinfo=UTC)


@pytest.fixture(scope="module")
def approved() -> RiskDecision:
    # Built once per module: constructing a NYSE calendar is the slow part.
    from src.config.loader import load_config
    from src.data.calendar import MarketCalendar
    from src.risk.blackout import BlackoutChecker
    from src.risk.engine import RiskEngine
    from src.risk.killswitch import KillSwitch
    from src.signals.calibration import evaluate_calibration

    cfg = load_config(cli_env="paper", env={"RUKI_ENV": "paper"})
    engine = RiskEngine(cfg, BlackoutChecker(cfg.blackouts, MarketCalendar("NYSE")), KillSwitch())
    state = PortfolioState(equity=2000, peak_equity=2000, as_of=MID_SESSION)
    calibration = evaluate_calibration([0.6] * 47, [1] * 28 + [0] * 19)
    d = engine.evaluate(make_signal(), state, calibration, sector="tech", margin_rate=0.2)
    assert d.approved
    return d


def ctx(**feature_values) -> MarketContext:
    return MarketContext(
        ticker="AAPL", ts=MID_SESSION, decision=pd.Series(feature_values, dtype=object),
        regime=Regime.TREND, sector="ctx_sector", reference_price=101.5,
    )  # fmt: skip


# ---------------------------------------------------------------------------
# rationale
# ---------------------------------------------------------------------------


class TestSealRationale:
    def test_seal_is_deterministic_32_hex_and_verifies(self, approved):
        a = seal_rationale(make_signal(), approved, 12.5, 1.25, at=AT)
        b = seal_rationale(make_signal(), approved, 12.5, 1.25, at=AT)
        assert a.seal == b.seal and len(a.seal) == 32 and int(a.seal, 16) >= 0
        assert a.verify()
        a.assert_intact()

    @pytest.mark.parametrize(
        "field, value",
        [
            ("neden_calismali", "changed"),
            ("neden_yanilmis_olurum", "changed"),
            ("beklenen_deger_usd", 13.0),
            ("tahmini_maliyet_usd", 2.0),
            ("guven_skoru", 0.71),
            ("sealed_at", AT + timedelta(seconds=1)),
        ],
    )
    def test_tampering_any_sealed_field_is_detected(self, approved, field, value):
        s = seal_rationale(make_signal(), approved, 12.5, 1.25, at=AT)
        forged = dataclasses.replace(s, **{field: value})
        assert not forged.verify()
        with pytest.raises(RationaleTamperError, match="muhru tutmuyor"):
            forged.assert_intact()

    def test_changes_below_six_decimals_are_not_detected(self, approved):
        s = seal_rationale(make_signal(), approved, 12.5, 1.25, at=AT)
        assert dataclasses.replace(s, beklenen_deger_usd=12.5 + 4e-7).verify()
        assert not dataclasses.replace(s, beklenen_deger_usd=12.5 + 6e-6).verify()

    def test_context_is_NOT_covered_by_the_seal(self, approved):
        # Characterization: entry/stop/target/size live in `context`, outside the hash.
        s = seal_rationale(make_signal(), approved, 12.5, 1.25, at=AT)
        forged = dataclasses.replace(s, context={**s.context, "stop": 1.0, "size": 9999})
        assert forged.verify()

    def test_same_instant_in_other_timezone_gives_same_seal(self, approved):
        zurich = timezone(timedelta(hours=1))
        a = seal_rationale(make_signal(), approved, 1.0, 0.1, at=AT)
        b = seal_rationale(make_signal(), approved, 1.0, 0.1, at=AT.astimezone(zurich))
        assert a.seal == b.seal and b.sealed_at == AT and b.sealed_at.utcoffset() == timedelta(0)

    def test_naive_at_rejected(self, approved):
        with pytest.raises(ValueError, match="naive"):
            seal_rationale(make_signal(), approved, 1.0, 0.1, at=datetime(2026, 3, 9, 14, 30))

    def test_default_at_is_now_utc(self, approved):
        s = seal_rationale(make_signal(), approved, 1.0, 0.1)
        assert abs((datetime.now(UTC) - s.sealed_at).total_seconds()) < 30

    def test_text_is_stripped_before_sealing(self, approved):
        sig = make_signal()
        object.__setattr__(sig.rationale, "neden_calismali", "  why \n")
        s = seal_rationale(sig, approved, 1.0, 0.1, at=AT)
        assert s.neden_calismali == "why" and s.verify()

    @pytest.mark.parametrize("field", ["neden_calismali", "neden_yanilmis_olurum"])
    def test_blank_rationale_refused_even_if_validation_was_bypassed(self, approved, field):
        sig = make_signal()
        object.__setattr__(sig.rationale, field, "   ")
        with pytest.raises(ValueError, match="gerekce eksik"):
            seal_rationale(sig, approved, 1.0, 0.1, at=AT)

    def test_context_builtin_keys_override_extra_context_and_input_not_mutated(self, approved):
        extra = {"entry": -1, "mine": "kept"}
        s = seal_rationale(make_signal(), approved, 1.0, 0.1, extra_context=extra, at=AT)
        assert s.context["entry"] == 100.0 and s.context["mine"] == "kept"
        assert extra == {"entry": -1, "mine": "kept"}

    def test_context_contents_for_approved_decision(self, approved):
        c = seal_rationale(make_signal(), approved, 1.0, 0.1, at=AT).context
        assert c["strategy"] == "trend_breakout" and c["strategy_version"] == "1.0.0"
        assert c["regime"] == "trend" and (c["stop"], c["target"], c["reward_risk"]) == (
            96.5,
            107.0,
            2.0,
        )
        assert c["leverage"] == approved.leverage.leverage and c["calibration_locked"] is True
        assert c["size"] == approved.size.size and c["notional_usd"] == round(
            approved.size.notional_usd, 2
        )

    def test_context_without_leverage_or_size(self):
        d = RiskDecision.reject(
            __import__("src.risk.engine", fromlist=["RejectCode"]).RejectCode.PAUSED, "x"
        )
        c = seal_rationale(make_signal(), d, 0.0, 0.0, at=AT).context
        assert "leverage" not in c and "size" not in c and "calibration_locked" not in c

    def test_nan_numbers_still_seal_and_verify(self, approved):
        s = seal_rationale(make_signal(), approved, float("nan"), float("inf"), at=AT)
        assert s.verify()  # json emits NaN/Infinity tokens; deterministic

    def test_compute_seal_matches_documented_payload(self):
        import hashlib

        payload = json.dumps(
            {"why": "a", "why_not": "b", "ev": 1.0, "cost": 2.0, "confidence": 0.5, "at": AT.isoformat()},
            sort_keys=True, ensure_ascii=False,
        )  # fmt: skip
        assert (
            _compute_seal("a", "b", 1.0, 2.0, 0.5, AT)
            == hashlib.sha256(payload.encode()).hexdigest()[:32]
        )

    def test_unicode_text_sealed_without_ascii_escaping(self, approved):
        sig = make_signal()
        object.__setattr__(sig.rationale, "neden_calismali", "gerekçe ğüşiöç")
        assert seal_rationale(sig, approved, 1.0, 0.1, at=AT).verify()

    def test_frozen(self, approved):
        s = seal_rationale(make_signal(), approved, 1.0, 0.1, at=AT)
        with pytest.raises(AttributeError):
            s.seal = "x"  # type: ignore[misc]


class TestSealedRationaleViews:
    def _s(self, **kw) -> SealedRationale:
        base = dict(
            neden_calismali="w", neden_yanilmis_olurum="n", beklenen_deger_usd=1.23456789,
            tahmini_maliyet_usd=0.123456789, guven_skoru=0.7123456, sealed_at=AT, seal="s",
        )  # fmt: skip
        base.update(kw)
        return SealedRationale(**base)

    def test_as_dict_rounds_and_omits_empty_context(self):
        d = self._s().as_dict()
        assert d["beklenen_deger_usd"] == 1.2346 and d["tahmini_maliyet_usd"] == 0.1235
        assert d["guven_skoru"] == 0.7123 and d["sealed_at"] == AT.isoformat()
        assert "context" not in d

    def test_as_dict_includes_non_empty_context(self):
        assert self._s(context={"a": 1}).as_dict()["context"] == {"a": 1}

    def test_as_dict_is_json_serialisable(self):
        json.dumps(self._s(context={"a": 1}).as_dict())

    def test_render(self):
        assert self._s().render() == (
            "NEDEN CALISMALI: w\nNEDEN YANILMIS OLURUM: n\n"
            "Beklenen deger: 1.23 $ | Tahmini maliyet: 0.12 $ | Guven: 0.71"
        )


# ---------------------------------------------------------------------------
# snapshot
# ---------------------------------------------------------------------------


class TestCaptureSnapshot:
    def _state(self, **kw) -> PortfolioState:
        pos = [OpenPosition("MSFT", __import__("src.core.types", fromlist=["Direction"]).Direction.LONG,
                            2.0, 100.0, 95.0, "s", MID_SESSION, 0.2)]  # fmt: skip
        return PortfolioState(equity=1800.123456, peak_equity=2000.0, positions=pos, as_of=MID_SESSION,
                              trades_this_week=3, realized_pnl_today=-12.345, realized_pnl_week=-30.557, **kw)  # fmt: skip

    def test_features_filtered_rounded_and_missing_omitted(self, approved):
        c = ctx(ema_9=1.23456789, rsi_14=55.0, atr_14=float("nan"), unknown_key=9.0, obv=None)
        snap = capture_snapshot(c, make_signal(), approved, self._state())
        assert snap.features == {"ema_9": 1.234568, "rsi_14": 55.0}

    def test_all_declared_feature_keys_captured(self, approved):
        c = ctx(**{k: 1.0 for k in FEATURE_KEYS})
        snap = capture_snapshot(c, make_signal(), approved, self._state())
        assert set(snap.features) == set(FEATURE_KEYS) and len(FEATURE_KEYS) == len(
            set(FEATURE_KEYS)
        )

    def test_market_block(self, approved):
        snap = capture_snapshot(
            ctx(), make_signal(), approved, self._state(),
            spread_pct=0.00123456789, session_minutes_from_open=93.456, vix=18.5, index_return=-0.004,
        )  # fmt: skip
        m = snap.market
        assert m["regime"] == "trend" and m["sector"] == "ctx_sector"
        assert (m["hour_utc"], m["minute_utc"], m["weekday"]) == (16, 0, 1)  # Tue 03-03 16:00 UTC
        assert m["spread_pct"] == 0.001235 and m["session_minutes_from_open"] == 93.5
        assert (
            m["vix"] == 18.5 and m["index_daily_return"] == -0.004 and m["reference_price"] == 101.5
        )
        assert m["relative_strength"] is None and m["beta"] is None

    def test_optional_market_inputs_none(self, approved):
        m = capture_snapshot(ctx(), make_signal(), approved, self._state()).market
        assert (
            m["spread_pct"] is None and m["session_minutes_from_open"] is None and m["vix"] is None
        )

    def test_zero_values_are_kept_not_treated_as_missing(self, approved):
        m = capture_snapshot(
            ctx(), make_signal(), approved, self._state(), spread_pct=0.0, session_minutes_from_open=0.0
        ).market  # fmt: skip
        assert m["spread_pct"] == 0.0 and m["session_minutes_from_open"] == 0.0

    def test_sector_argument_wins_over_context(self, approved):
        assert (
            capture_snapshot(ctx(), make_signal(), approved, self._state(), sector="arg").market[
                "sector"
            ]
            == "arg"
        )

    def test_non_utc_context_ts_normalised(self, approved):
        c = ctx()
        c.ts = datetime(2026, 3, 9, 20, 5, tzinfo=timezone(timedelta(hours=-4)))  # 00:05 UTC Tue
        m = capture_snapshot(c, make_signal(), approved, self._state()).market
        assert (m["hour_utc"], m["minute_utc"], m["weekday"]) == (0, 5, 1)

    def test_naive_context_ts_rejected(self, approved):
        c = ctx()
        c.ts = datetime(2026, 3, 9, 20, 5)
        with pytest.raises(ValueError, match="naive"):
            capture_snapshot(c, make_signal(), approved, self._state())

    def test_portfolio_block(self, approved):
        p = capture_snapshot(ctx(), make_signal(), approved, self._state()).portfolio
        assert p == {
            "equity": 1800.12, "peak_equity": 2000.0, "drawdown_pct": 0.099938, "open_positions": 1,
            "gross_leverage": 0.1111, "margin_used_pct": 0.0222, "trades_this_week": 3,
            "realized_pnl_today": -12.35, "realized_pnl_week": -30.56,
        }  # fmt: skip

    def test_news_block_truncation_and_flags(self, approved):
        c = ctx()
        c.news_score, c.news_importance, c.news_headline = 0.4, 0.8, "x" * 500
        n = capture_snapshot(c, make_signal(), approved, self._state()).news
        assert len(n["headline"]) == 200 and n["had_news"] is True and n["score"] == 0.4

    def test_news_empty_headline_becomes_none_and_zero_importance_is_no_news(self, approved):
        c = ctx()
        c.news_headline = ""
        n = capture_snapshot(c, make_signal(), approved, self._state()).news
        assert n["headline"] is None and n["had_news"] is False

    def test_execution_block_for_approved(self, approved):
        e = capture_snapshot(ctx(), make_signal(), approved, self._state()).execution
        assert e["strategy"] == "trend_breakout" and e["reward_risk"] == 2.0
        assert e["leverage_used"] == approved.leverage.leverage and e["calibration_locked"] is True
        assert e["size"] == approved.size.size and e["margin_required"] == round(
            approved.size.margin_required_usd, 2
        )
        assert (e["entry"], e["stop"], e["target"], e["confidence"]) == (100.0, 96.5, 107.0, 0.7)

    def test_execution_block_for_reject_without_size_or_leverage(self):
        from src.risk.engine import RejectCode

        d = RiskDecision.reject(RejectCode.PAUSED, "x")
        e = capture_snapshot(ctx(), make_signal(), d, self._state()).execution
        assert e["leverage_used"] is None and e["calibration_locked"] is None
        assert e["size"] is None and e["margin_required"] is None

    def test_snapshot_shape_and_frozen(self, approved):
        snap = capture_snapshot(ctx(ema_9=1.0), make_signal(), approved, self._state())
        assert (
            isinstance(snap, FeatureSnapshot) and snap.ticker == "AAPL" and snap.ts == MID_SESSION
        )
        assert snap.feature_count == (
            len(snap.features)
            + len(snap.market)
            + len(snap.portfolio)
            + len(snap.news)
            + len(snap.execution)
        )
        assert snap.feature_count == 1 + 12 + 9 + 4 + 11
        with pytest.raises(AttributeError):
            snap.ticker = "X"  # type: ignore[misc]

    def test_as_dict_is_json_serialisable_and_keyed(self, approved):
        d = capture_snapshot(ctx(ema_9=1.0), make_signal(), approved, self._state()).as_dict()
        assert list(d) == ["ts", "ticker", "features", "market", "portfolio", "news", "execution"]
        assert d["ts"] == MID_SESSION.isoformat()
        json.dumps(d)

    def test_zero_equity_state_does_not_crash(self, approved):
        s = PortfolioState(equity=0.0, peak_equity=0.0, as_of=MID_SESSION)
        p = capture_snapshot(ctx(), make_signal(), approved, s).portfolio
        assert p["gross_leverage"] == float("inf") and p["drawdown_pct"] == 0.0


class TestSnapshotToFrame:
    def test_flattens_with_four_letter_group_prefixes(self):
        snaps = [
            {"ticker": "A", "ts": "t1", "features": {"rsi_14": 50}, "market": {"vix": 20},
             "portfolio": {"equity": 1}, "news": {"score": 0.1}, "execution": {"size": 2}},
            {"ticker": "B", "ts": "t2", "features": {"rsi_14": 60}},
        ]  # fmt: skip
        df = snapshot_to_frame(snaps)
        assert list(df.columns) == [
            "feat_rsi_14", "mark_vix", "port_equity", "news_score", "exec_size", "ticker", "ts",
        ]  # fmt: skip
        assert df["ticker"].tolist() == ["A", "B"]
        assert df.loc[1, "feat_rsi_14"] == 60 and pd.isna(df.loc[1, "mark_vix"])

    def test_empty_list_gives_empty_frame(self):
        assert snapshot_to_frame([]).empty

    def test_missing_or_none_groups_and_ids(self):
        df = snapshot_to_frame([{"features": None}, {}])
        assert len(df) == 2 and df["ticker"].isna().all() and df["ts"].isna().all()

    def test_round_trips_real_snapshot(self, approved):
        d = capture_snapshot(
            ctx(ema_9=1.5), make_signal(), approved, PortfolioState(2000, 2000, as_of=MID_SESSION)
        ).as_dict()
        row = snapshot_to_frame([d]).iloc[0]
        assert (
            row["feat_ema_9"] == 1.5
            and row["exec_strategy"] == "trend_breakout"
            and row["ticker"] == "AAPL"
        )
