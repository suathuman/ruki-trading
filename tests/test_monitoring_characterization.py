"""Characterization tests: monitoring/metrics.py, alerts.py, status.py.

RUKI_ALERT_LOG is redirected to tmp_path by the autouse fixture in
tests/conftest.py; every AlertLog here additionally uses an explicit tmp path.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import src.monitoring.alerts as alerts_mod
import src.monitoring.metrics as metrics_mod
from src.monitoring.alerts import DEDUPE_WINDOW, Alert, AlertLog, Severity, default_path
from src.monitoring.metrics import Heartbeat, IexSipDivergence, MetricsRegistry
from src.monitoring.status import SystemStatus, format_positions

T0 = datetime(2026, 3, 9, 14, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# metrics
# ---------------------------------------------------------------------------


@pytest.fixture
def clock(monkeypatch):
    """Controllable now_utc for metrics and alerts."""
    box = {"now": T0}
    monkeypatch.setattr(metrics_mod, "now_utc", lambda: box["now"])
    monkeypatch.setattr(alerts_mod, "now_utc", lambda: box["now"])
    return box


class TestHeartbeat:
    def test_never_beat_is_infinitely_silent_and_unhealthy(self):
        hb = Heartbeat("x")
        assert hb.silence_seconds() == float("inf") and not hb.is_healthy() and hb.beat_count == 0

    def test_healthy_boundary_inclusive(self, clock):
        hb = Heartbeat("x", max_silence_seconds=300.0)
        hb.beat()
        assert hb.is_healthy(T0 + timedelta(seconds=300))
        assert not hb.is_healthy(T0 + timedelta(seconds=300, microseconds=1))
        assert hb.silence_seconds(T0 + timedelta(seconds=42)) == 42.0

    def test_beat_updates_time_and_count(self, clock):
        hb = Heartbeat("x")
        hb.beat()
        clock["now"] = T0 + timedelta(seconds=10)
        hb.beat()
        assert hb.beat_count == 2 and hb.last_beat == T0 + timedelta(seconds=10)

    def test_reference_before_last_beat_gives_negative_silence_still_healthy(self, clock):
        hb = Heartbeat("x")
        hb.beat()
        assert hb.silence_seconds(T0 - timedelta(seconds=5)) == -5.0 and hb.is_healthy(
            T0 - timedelta(seconds=5)
        )


class TestMetricsRegistry:
    def test_counters_gauges_means(self):
        r = MetricsRegistry()
        assert r.counter("c") == 0 and r.get_gauge("g") is None and r.mean("m") is None
        r.increment("c")
        r.increment("c", 4)
        r.increment("neg", -2)
        r.gauge("g", 1.5)
        r.gauge("g", 2.5)
        r.observe("m", 1.0)
        r.observe("m", 4.0)
        assert (
            r.counter("c") == 5
            and r.counter("neg") == -2
            and r.get_gauge("g") == 2.5
            and r.mean("m") == 2.5
        )

    def test_reading_missing_names_does_not_create_them(self):
        r = MetricsRegistry()
        r.counter("nope")
        r.mean("nope")
        assert r.snapshot()["counters"] == {} and r.snapshot()["means"] == {}

    def test_sample_window_is_bounded(self):
        r = MetricsRegistry(window=3)
        for v in (100.0, 1.0, 2.0, 3.0):
            r.observe("m", v)
        assert r.mean("m") == 2.0  # 100 evicted

    def test_heartbeat_registered_once_first_threshold_wins(self):
        r = MetricsRegistry()
        a = r.heartbeat("loop", max_silence_seconds=10.0)
        b = r.heartbeat("loop", max_silence_seconds=999.0)
        assert a is b and b.max_silence_seconds == 10.0

    def test_beat_creates_and_beats(self, clock):
        r = MetricsRegistry()
        r.beat("loop", 60.0)
        r.beat("loop")
        hb = r.heartbeat("loop")
        assert hb.beat_count == 2 and hb.max_silence_seconds == 60.0

    def test_unhealthy_heartbeats(self, clock):
        r = MetricsRegistry()
        r.heartbeat("never", 5.0)
        r.beat("fresh", 5.0)
        r.beat("old", 5.0)
        r.heartbeat("old").last_beat = T0 - timedelta(seconds=6)
        assert {h.name for h in r.unhealthy_heartbeats()} == {"never", "old"}
        assert {h.name for h in r.unhealthy_heartbeats(T0 + timedelta(seconds=6))} == {
            "never",
            "old",
            "fresh",
        }

    def test_uptime(self, clock):
        r = MetricsRegistry()
        clock["now"] = T0 + timedelta(seconds=90)
        assert r.uptime_seconds == 90.0

    def test_snapshot_shape_and_rounding(self, clock):
        r = MetricsRegistry()
        r.increment("c", 2)
        r.gauge("g", 0.5)
        for v in (1.0, 2.0, 2.0):
            r.observe("m", v)
        r.beat("hb", 5.0)
        r.heartbeat("never", 5.0)
        clock["now"] = T0 + timedelta(seconds=1.26)
        snap = r.snapshot()
        assert snap["uptime_seconds"] == 1.3
        assert snap["counters"] == {"c": 2} and snap["gauges"] == {"g": 0.5}
        assert snap["means"] == {"m": round(5 / 3, 6)}
        assert snap["heartbeats"]["hb"] == {"silence_seconds": 1.3, "healthy": True, "beats": 1}
        assert snap["heartbeats"]["never"]["healthy"] is False
        assert snap["heartbeats"]["never"]["silence_seconds"] == float("inf")

    def test_snapshot_is_a_copy(self):
        r = MetricsRegistry()
        r.increment("c")
        snap = r.snapshot()
        snap["counters"]["c"] = 99
        assert r.counter("c") == 1

    def test_concurrent_increments_are_not_lost(self):
        r = MetricsRegistry()

        def work():
            for _ in range(500):
                r.increment("c")

        threads = [threading.Thread(target=work) for _ in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert r.counter("c") == 2000

    def test_module_registry_singleton(self):
        assert isinstance(metrics_mod.REGISTRY, MetricsRegistry)


class TestIexSipDivergence:
    def test_empty(self):
        d = IexSipDivergence()
        assert d.n == 0 and d.mean_absolute_deviation_pct == 0.0 and d.max_deviation_pct == 0.0
        assert not d.is_acceptable() and d.render() == "IEX/SIP sapma: olcum yok"

    def test_non_positive_prices_ignored(self):
        d = IexSipDivergence()
        for iex, sip in [(0.0, 100.0), (100.0, 0.0), (-1.0, 100.0), (100.0, -1.0)]:
            d.record(iex, sip)
        assert d.n == 0

    def test_deviation_relative_to_sip(self):
        d = IexSipDivergence()
        d.record(101.0, 100.0)
        d.record(98.0, 100.0)
        assert d.n == 2
        assert d.mean_absolute_deviation_pct == pytest.approx(0.015)
        assert d.max_deviation_pct == pytest.approx(0.02)

    def test_acceptable_needs_30_samples_and_threshold_inclusive(self):
        d = IexSipDivergence()
        for _ in range(29):
            d.record(100.0, 100.0)
        assert not d.is_acceptable()  # n == 29
        d.record(100.0, 100.0)
        assert d.is_acceptable()  # n == 30
        d2 = IexSipDivergence([(100.2, 100.0)] * 30)
        assert d2.is_acceptable(threshold=0.002 + 1e-12)
        assert not d2.is_acceptable(threshold=0.0019)

    def test_render_verdicts(self):
        good = IexSipDivergence([(100.0, 100.0)] * 30)
        bad = IexSipDivergence([(101.0, 100.0)] * 30)
        assert "kabul edilebilir" in good.render() and "n=30" in good.render()
        assert "YUKSEK" in bad.render() and "%1.000" in bad.render()
        few = IexSipDivergence([(100.0, 100.0)] * 5)
        assert "YUKSEK" in few.render()  # too few samples is reported as not acceptable


# ---------------------------------------------------------------------------
# alerts
# ---------------------------------------------------------------------------


@pytest.fixture
def log_(tmp_path) -> AlertLog:
    return AlertLog(tmp_path / "ledger" / "alerts.jsonl", echo=False)


def lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


class TestAlertPaths:
    def test_env_override_used(self, monkeypatch, tmp_path):
        monkeypatch.setenv("RUKI_ALERT_LOG", str(tmp_path / "x.jsonl"))
        assert default_path() == tmp_path / "x.jsonl"

    def test_conftest_redirect_is_active(self):
        import os

        assert os.environ["RUKI_ALERT_LOG"].endswith("alerts.jsonl")
        assert AlertLog().path == Path(os.environ["RUKI_ALERT_LOG"])

    def test_fallback_is_repo_data_dir_without_touching_it(self, monkeypatch):
        monkeypatch.delenv("RUKI_ALERT_LOG", raising=False)
        p = default_path()
        assert p.parts[-2:] == ("data", "alerts.jsonl") and p.is_absolute()
        monkeypatch.setenv("RUKI_ALERT_LOG", "")
        assert default_path() == p  # empty override ignored

    def test_parent_dir_created_on_first_write(self, log_):
        assert not log_.path.parent.exists()
        log_.send("hi")
        assert log_.path.exists()


class TestSeverityAndAlert:
    def test_rank_and_label(self):
        assert [s.rank for s in (Severity.INFO, Severity.WARNING, Severity.CRITICAL)] == [0, 1, 2]
        assert [s.label for s in (Severity.INFO, Severity.WARNING, Severity.CRITICAL)] == [
            "BILGI",
            "UYARI",
            "KRITIK",
        ]

    def test_needs_attention_only_unacked_critical(self):
        assert Alert(T0, Severity.CRITICAL, "x").needs_attention
        assert not Alert(T0, Severity.CRITICAL, "x", acknowledged=True).needs_attention
        assert not Alert(T0, Severity.WARNING, "x").needs_attention

    def test_signature_truncates_text_at_120(self):
        a = Alert(T0, Severity.INFO, "a" * 120 + "X", source="s")
        b = Alert(T0, Severity.INFO, "a" * 120 + "Y", source="s")
        assert a.signature == b.signature == "info|s|" + "a" * 120

    def test_dict_roundtrip(self):
        a = Alert(T0, Severity.WARNING, "t", "src", 3, True)
        assert Alert.from_dict(a.as_dict()) == a

    def test_from_dict_defaults_and_errors(self):
        a = Alert.from_dict({"ts": T0.isoformat(), "severity": "info", "text": "t"})
        assert a.source == "" and a.count == 1 and not a.acknowledged
        with pytest.raises(KeyError):
            Alert.from_dict({"ts": T0.isoformat(), "severity": "info"})
        with pytest.raises(ValueError):
            Alert.from_dict({"ts": T0.isoformat(), "severity": "nope", "text": "t"})

    def test_render_uses_zurich_time_across_dst(self):
        before = Alert(datetime(2026, 3, 29, 0, 59, tzinfo=UTC), Severity.INFO, "t").render()
        after = Alert(datetime(2026, 3, 29, 1, 0, tzinfo=UTC), Severity.INFO, "t").render()
        assert "29.03 01:59" in before and "29.03 03:00" in after

    def test_render_marks_only_pending_critical_and_shows_count_and_source(self):
        crit = Alert(T0, Severity.CRITICAL, "boom", "feed", count=4).render()
        assert crit.startswith("  ! ") and "[feed]" in crit and crit.endswith("boom (x4)")
        assert Alert(T0, Severity.CRITICAL, "boom", acknowledged=True).render().startswith("    ")
        assert Alert(T0, Severity.WARNING, "w").render().startswith("    ")
        assert (
            "(x" not in Alert(T0, Severity.INFO, "i").render()
            and "[" not in Alert(T0, Severity.INFO, "i").render()
        )


class TestDedupe:
    def test_identical_alert_within_window_merged(self, log_, clock):
        log_.critical("feed down", "feed")
        clock["now"] = T0 + timedelta(minutes=5)
        log_.critical("feed down", "feed")
        rows = lines(log_.path)
        assert len(rows) == 1 and rows[0]["count"] == 2
        assert rows[0]["ts"] == (T0 + timedelta(minutes=5)).isoformat()  # window slides
        assert len(log_.sent) == 2  # in-memory list keeps every event

    def test_window_boundary_inclusive(self, log_, clock):
        log_.warning("w")
        clock["now"] = T0 + DEDUPE_WINDOW
        log_.warning("w")
        assert len(lines(log_.path)) == 1
        clock["now"] = T0 + DEDUPE_WINDOW + DEDUPE_WINDOW + timedelta(microseconds=1)
        log_.warning("w")
        assert len(lines(log_.path)) == 2

    def test_just_past_window_is_new_entry(self, log_, clock):
        log_.warning("w")
        clock["now"] = T0 + DEDUPE_WINDOW + timedelta(microseconds=1)
        log_.warning("w")
        assert [r["count"] for r in lines(log_.path)] == [1, 1]

    def test_sliding_window_keeps_merging_a_steady_stream(self, log_, clock):
        for i in range(10):
            clock["now"] = T0 + timedelta(minutes=10 * i)
            log_.warning("steady")
        rows = lines(log_.path)
        assert len(rows) == 1 and rows[0]["count"] == 10

    @pytest.mark.parametrize(
        "second",
        [
            ("w", Severity.CRITICAL, "s"),
            ("other", Severity.WARNING, "s"),
            ("w", Severity.WARNING, "t"),
        ],
    )
    def test_different_signature_not_merged(self, log_, second):
        log_.send("w", Severity.WARNING, "s")
        log_.send(*second)
        assert len(lines(log_.path)) == 2

    def test_acknowledged_last_entry_is_not_merged_into(self, log_):
        log_.critical("c")
        assert log_.acknowledge_all() == 1
        log_.critical("c")
        rows = lines(log_.path)
        assert [(r["acknowledged"], r["count"]) for r in rows] == [(True, 1), (False, 1)]

    def test_only_the_last_entry_is_considered(self, log_):
        log_.warning("A")
        log_.warning("B")
        log_.warning("A")
        assert [r["text"] for r in lines(log_.path)] == ["A", "B", "A"]

    def test_text_differing_after_120_chars_merges(self, log_):
        log_.warning("a" * 120 + "1")
        log_.warning("a" * 120 + "2")
        rows = lines(log_.path)
        assert len(rows) == 1 and rows[0]["count"] == 2 and rows[0]["text"].endswith("1")


class TestReadWrite:
    def test_send_returns_true_and_records_in_memory(self, log_):
        assert log_.send("x", Severity.INFO, "s") is True
        assert log_.sent[0].text == "x"

    def test_corrupt_and_blank_lines_are_skipped(self, log_):
        log_.path.parent.mkdir(parents=True)
        good = Alert(T0, Severity.CRITICAL, "good").as_dict()
        log_.path.write_text(
            "\n".join(["not json", "", json.dumps({"ts": "bad"}), json.dumps({"ts": T0.isoformat(), "severity": "zzz", "text": "t"}),
                       json.dumps(good)]) + "\n",
            encoding="utf-8",
        )  # fmt: skip
        assert [a.text for a in log_._read_all()] == ["good"]

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "BUG: src/monitoring/alerts.py:213 only catches (JSONDecodeError, KeyError, ValueError); "
            "a line that is valid JSON but not an object (e.g. `[1,2]`, `5`, `null`) makes "
            "Alert.from_dict (alerts.py:109) raise TypeError, which escapes _read_all -> "
            "_merge_recent -> send(), so ONE such line makes every later alert (incl. kill-switch "
            "criticals) raise instead of being recorded. LIVE: AlertLog is the orchestrator notifier "
            "(src/orchestrator.py:294) and the Reconciler's on_alert."
        ),
    )
    @pytest.mark.parametrize("junk", ["[1,2]", "5", "null", '"str"'])
    def test_valid_json_non_object_line_should_be_skipped_like_other_corruption(self, log_, junk):
        log_.path.parent.mkdir(parents=True)
        log_.path.write_text(junk + "\n", encoding="utf-8")
        assert log_.send("must still be recorded", Severity.CRITICAL) is True
        assert [a.text for a in log_.pending()] == ["must still be recorded"]

    def test_unwritable_ledger_never_raises_and_logs_error(self, tmp_path, caplog):
        blocker = tmp_path / "file_not_dir"
        blocker.write_text("x")
        al = AlertLog(blocker / "alerts.jsonl", echo=False)
        with caplog.at_level(logging.ERROR, logger=alerts_mod.log.name):
            assert al.critical("lost?") is True
        assert any("alarm defterine yazilamadi" in r.message for r in caplog.records)
        assert al.sent and al.sent[0].text == "lost?"  # still kept in memory

    def test_unwritable_rewrite_logged(self, log_, monkeypatch, caplog):
        log_.critical("c")
        log_.path.chmod(0o444)  # readable, not writable
        if os.access(log_.path, os.W_OK):  # running as root: cannot simulate
            pytest.skip("file stays writable (root)")
        with caplog.at_level(logging.ERROR, logger=alerts_mod.log.name):
            assert log_.acknowledge_all() == 1  # count is returned even if persisting failed
        assert any("alarm defteri yazilamadi" in r.message for r in caplog.records)
        log_.path.chmod(0o644)

    @pytest.mark.parametrize(
        "sev, level",
        [
            (Severity.INFO, logging.INFO),
            (Severity.WARNING, logging.WARNING),
            (Severity.CRITICAL, logging.CRITICAL),
        ],
    )
    def test_echo_logs_at_matching_level(self, tmp_path, caplog, sev, level):
        al = AlertLog(tmp_path / "a.jsonl", echo=True)
        with caplog.at_level(logging.DEBUG, logger=alerts_mod.log.name):
            al.send("hello", sev)
        rec = [r for r in caplog.records if "hello" in r.getMessage()]
        assert rec and rec[0].levelno == level and sev.label in rec[0].getMessage()

    def test_echo_false_is_silent(self, log_, caplog):
        with caplog.at_level(logging.DEBUG, logger=alerts_mod.log.name):
            log_.critical("quiet")
        assert not [r for r in caplog.records if "quiet" in r.getMessage()]


class TestQueries:
    def _fill(self, log_, clock):
        log_.send("i1", Severity.INFO, "a")
        clock["now"] += timedelta(minutes=1)
        log_.warning("w1", "a")
        clock["now"] += timedelta(minutes=1)
        log_.critical("c1", "a")
        clock["now"] += timedelta(minutes=1)
        log_.critical("c2", "b")

    def test_recent_limit_and_min_severity(self, log_, clock):
        self._fill(log_, clock)
        assert [a.text for a in log_.recent()] == ["i1", "w1", "c1", "c2"]
        assert [a.text for a in log_.recent(limit=2)] == ["c1", "c2"]
        assert [a.text for a in log_.recent(min_severity=Severity.WARNING)] == ["w1", "c1", "c2"]
        assert [a.text for a in log_.recent(min_severity=Severity.CRITICAL, limit=1)] == ["c2"]

    def test_pending_and_acknowledge_all(self, log_, clock):
        self._fill(log_, clock)
        assert [a.text for a in log_.pending()] == ["c1", "c2"]
        assert log_.acknowledge_all() == 2
        assert log_.pending() == [] and log_.acknowledge_all() == 0
        assert [a.acknowledged for a in log_._read_all()] == [False, False, True, True]

    def test_acknowledge_with_empty_ledger(self, log_):
        assert log_.acknowledge_all() == 0 and not log_.path.exists()

    def test_summary_empty(self, log_):
        assert log_.summary() == {
            "total": 0,
            "pending_critical": 0,
            "last_24h": 0,
            "last_alert": None,
        }

    def test_summary_24h_boundary_inclusive(self, log_, clock):
        log_.warning("old")
        clock["now"] = T0 + timedelta(days=1)  # old is exactly 24 h old -> counted
        log_.critical("new")
        s = log_.summary()
        assert s["total"] == 2 and s["last_24h"] == 2 and s["pending_critical"] == 1
        assert s["last_alert"] == clock["now"].isoformat()
        clock["now"] = T0 + timedelta(days=1, microseconds=1)
        assert log_.summary()["last_24h"] == 1

    def test_render_empty(self, log_):
        text = log_.render()
        assert "Onaylanmamis kritik alarm yok." in text and "SON" not in text
        assert text.startswith("=" * 72) and text.endswith("=" * 72)

    def test_render_pending_then_recent_and_ack_hint(self, log_, clock):
        self._fill(log_, clock)
        text = log_.render()
        assert "ONAYLANMAMIS KRITIK ALARM: 2" in text and "scripts/alerts.py --ack" in text
        assert "SON 4 KAYIT:" in text
        assert text.index("ONAYLANMAMIS") < text.index("SON 4")

    def test_render_limit_and_after_ack(self, log_, clock):
        self._fill(log_, clock)
        assert "SON 2 KAYIT:" in log_.render(limit=2)
        log_.acknowledge_all()
        after = log_.render()
        assert (
            "Onaylanmamis kritik alarm yok." in after and "ONAYLANMAMIS KRITIK ALARM" not in after
        )


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------


def _status(**kw) -> SystemStatus:
    base = dict(
        environment="paper", broker="alpaca", is_running=True, kill_switch_engaged=False, is_paused=False,
        market_open=True, equity=1900.0, peak_equity=2000.0, open_positions=2, trades_this_week=3,
    )  # fmt: skip
    base.update(kw)
    return SystemStatus(**base)


class TestSystemStatus:
    @pytest.mark.parametrize(
        "kw, head",
        [
            (dict(kill_switch_engaged=True, is_paused=True), "KILL SWITCH DEVREDE"),
            (dict(is_paused=True), "DURAKLATILDI"),
            (dict(), "calisiyor"),
            (dict(is_running=False), "durdu"),
            (dict(kill_switch_engaged=True, is_running=False), "KILL SWITCH DEVREDE"),
        ],
    )
    def test_state_priority(self, kw, head):
        assert _status(**kw).render().splitlines()[0] == f"RUKI DURUM — {head}"

    def test_drawdown_pct(self):
        assert _status().drawdown_pct == pytest.approx(0.05)
        assert _status(equity=2100.0).drawdown_pct == 0.0  # above peak -> clamped
        assert _status(peak_equity=0.0).drawdown_pct == 0.0
        assert _status(peak_equity=-1.0).drawdown_pct == 0.0

    def test_full_render_minimal(self):
        assert _status().render() == "\n".join(
            [
                "RUKI DURUM — calisiyor",
                "Ortam: paper | Broker: alpaca",
                "Borsa: acik",
                "Ozkaynak: 1900.00 $ (drawdown %5.0)",
                "Acik pozisyon: 2 | Bu hafta islem: 3",
                "Son hata: yok",
            ]
        )

    def test_market_closed_text(self):
        assert "Borsa: kapali" in _status(market_open=False).render()

    def test_feed_age_stale_threshold_strictly_greater_than_5(self):
        assert "BAYAT" not in _status(feed_age_seconds=5.0).render()
        assert "Feed gecikmesi: 5.0 sn" in _status(feed_age_seconds=5.0).render()
        assert "Feed gecikmesi: 5.1 sn  ← BAYAT" in _status(feed_age_seconds=5.1).render()
        assert "Feed" not in _status(feed_age_seconds=None).render()
        assert (
            "Feed gecikmesi: 0.0 sn" in _status(feed_age_seconds=0.0).render()
        )  # 0 is not "missing"

    def test_last_reconcile_in_zurich_time(self):
        assert (
            "Son mutabakat: 2026-03-29 03:00 CEST"
            in _status(last_reconcile_at=datetime(2026, 3, 29, 1, 0, tzinfo=UTC)).render()
        )

    def test_uptime_hidden_at_zero_and_shown_in_hours(self):
        assert "Calisma suresi" not in _status(uptime_seconds=0.0).render()
        assert "Calisma suresi: 1.5 saat" in _status(uptime_seconds=5400.0).render()

    def test_last_error_text_and_empty_string_means_none(self):
        assert "Son hata: timeout" in _status(last_error="timeout").render()
        assert "Son hata: yok" in _status(last_error="").render()

    def test_section_order(self):
        text = _status(
            feed_age_seconds=1.0, last_reconcile_at=T0, uptime_seconds=3600.0, last_error="e"
        ).render()  # fmt: skip
        order = [
            "Ortam",
            "Borsa",
            "Ozkaynak",
            "Acik pozisyon",
            "Feed",
            "Son mutabakat",
            "Calisma",
            "Son hata",
        ]
        idx = [text.index(k) for k in order]
        assert idx == sorted(idx)


class TestFormatPositions:
    def test_empty(self):
        assert format_positions([]) == "Acik pozisyon yok."

    def test_full_entry(self):
        out = format_positions(
            [{"ticker": "AAPL", "direction": "long", "size": 5.5, "entry_price": 100.0, "stop": 96.5,
              "target": 107.0, "unrealized_pnl": -3.256, "neden_calismali": "breakout",
              "neden_yanilmis_olurum": "fails"}]
        )  # fmt: skip
        assert out.splitlines()[0] == "ACIK POZISYONLAR (1)" and out.splitlines()[1] == "─" * 40
        assert "AAPL long 5.5000 @ 100.00" in out
        assert "stop 96.5 | hedef 107.0 | PnL -3.26 $" in out
        assert "NEDEN: breakout" in out and "NEDEN YANILIRIM: fails" in out

    def test_missing_optional_fields_have_visible_placeholders(self):
        out = format_positions([{"ticker": "X", "direction": "short", "size": 1, "entry_price": 1}])
        assert "stop - | hedef - | PnL -" in out
        assert "(gerekce yok!)" in out and "NEDEN YANILIRIM: -" in out

    def test_positive_pnl_has_plus_sign_and_zero_pnl_is_not_missing(self):
        base = {"ticker": "X", "direction": "long", "size": 1, "entry_price": 1}
        assert "PnL +2.00 $" in format_positions([{**base, "unrealized_pnl": 2.0}])
        assert "PnL +0.00 $" in format_positions([{**base, "unrealized_pnl": 0.0}])

    def test_reasons_truncated_to_160_chars(self):
        out = format_positions(
            [{"ticker": "X", "direction": "long", "size": 1, "entry_price": 1,
              "neden_calismali": "a" * 300, "neden_yanilmis_olurum": "b" * 300}]
        )  # fmt: skip
        assert "a" * 160 in out and "a" * 161 not in out
        assert "b" * 160 in out and "b" * 161 not in out

    def test_multiple_positions_counted(self):
        p = {"ticker": "X", "direction": "long", "size": 1, "entry_price": 1}
        assert format_positions([p, p, p]).startswith("ACIK POZISYONLAR (3)")

    def test_missing_required_key_raises(self):
        with pytest.raises(KeyError):
            format_positions([{"ticker": "X"}])
