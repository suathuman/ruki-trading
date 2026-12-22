# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Commit messages in the history are written in Turkish; entries below are summarized in English.

## [Unreleased]

### Added
- `scripts/watchdog_check.py`: an independent heartbeat and stale-critical-alert checker with a
  macOS notification, meant for its own launchd job (not installed automatically). No false
  alarm right after the Mac wakes; never touches the bot or broker.
- Watchdog free-space check on the project and data disks: notification under 5 GB, critical
  alert under 2 GB, alert when the data disk is missing or unreadable.
- Research on similar systems from primary sources (`docs/arastirma/`): 13 open-source trading
  frameworks, a 56-row catalogue of how automated trading fails (SEC/FINRA/FCA orders, GitHub
  issues, quant pitfalls), broker/data API landscape for a Swiss-resident account, and 17
  commercial platforms. Fact-checked by an adversarial review; unverified claims about named
  firms removed or qualified. A lessons registry with a self-checking test and a review
  checklist (kept private for now).
- Characterization tests for time utilities (DST), venue hours, core types, earnings blackout,
  every risk-engine veto, reflect snapshot/rationale, monitoring metrics/alerts/status,
  Alpaca news and the gap study (526 tests; 11 of 12 modules at 100%). Strict xfails
  document: the correlation gate is never fed live (decision pending), a non-object JSON
  line can block the alert log, NaN inputs can reach the risk engine, the gap study uses
  summer-time session minutes year-round and samples placebo days with replacement.
- Characterization tests for all eight strategies, calibration, FX bridge, insider data and the
  stream parser (368 tests; strategies 98-100%). Twelve strict xfails document missing input
  guards (NaN scores/ranks that fire signals, high-ATR stops that raise instead of abstaining,
  insider-cluster ignoring its regime, non-finite FX rates, timestamp overflow); a fix is held
  for the next restart.
- `scripts/status.py` shows the control and risk state files (kill switch, operator pause,
  pending peak rebase, equity/peak/drawdown), read-only; `.env` is loaded in `main()`.
- Characterization tests for the aggregator, order manager, regime, risk state store, venues
  and the mock/Alpaca brokers (147 tests). A strict xfail documents that Alpaca
  `update_stop` passed `json_body=` to requests and always failed (fix held for restart).
- Characterization tests for sizing, margin simulation, FX provider, instrument map, market
  calendar, realized cost, fundamentals (SUE), universe and the insider-cluster strategy
  (198 tests; all at 99-100%). Strict xfails document: realized costs are never persisted
  (`costs.trade_id` is NOT NULL but the tracker writes None, and the error is swallowed),
  `SurpriseBook.nearest` returns the first rather than the closest match, and insider-cluster
  accepts a negative days-since-filing.
- Characterization tests for live modules: paper engine (79% -> 99%), relative strength,
  news scorer and wire parser (130 tests). Strict xfails document two live bugs held for a
  reviewed fix: `rolling_beta` mixes ddof (beta ~1.7% too high) and "removes going concern
  language" scores as bankruptcy news.
- Characterization tests for the data modules used by nightly maintenance (historical,
  quality, EDGAR, XBRL facts, index history; 188 tests). Three strict xfails document live
  data bugs held for a reviewed fix: a NaN tick or NaN OHLC passes the quality checks, and a
  failed SEC ticker->CIK lookup is cached for the whole run.
- Characterization tests for the research modules (edge_lab, pead, event_study,
  instrument_survey, target_seeker, feasibility, structure; 166 tests, 94-100% covered), with
  strict xfails documenting suspected research biases.
- Tests for the Streamlit dashboard (driven headless via `AppTest`, no port), healthcheck,
  shadow store and tax report (54 tests; dashboard 0% -> 90%).
- First tests for `src/learn` (157 tests; statistics checked against scipy, deflated Sharpe,
  Benjamini-Hochberg, validation boundaries); all learn modules at 99-100% line coverage.
- Attended-restart runbook `docs/YENIDEN_BASLATMA.md` (checks, rollback to the running commit).
- Characterization tests for the backtest engine and walk-forward (61 tests) and for
  `src/reflect` (52 tests, all reflect modules at 100% line coverage).
- Restart rehearsal test: demo config, both state files, kill → restart → reset/rebase → restart.
- Explicit all-rights-reserved `LICENSE` with a trading-risk disclaimer.
- Startup warning listing drawdown-ladder rungs that can never apply because the
  `risk.max_drawdown_pct` full stop triggers first (demo: rungs 0.45 and 0.60).
- GitHub Actions CI (ruff, mypy, pytest with coverage gate, pip-audit; all blocking).
- `requirements-dev.txt`, `.pre-commit-config.yaml`, `.dockerignore`.
- `CONTRIBUTING.md`, `SECURITY.md`, this changelog.
- 67 characterization tests for the position/trade stores and restart recovery
  (`position_store` and `trade_store` now at 100% line coverage).
- 63 HTTP-level tests for the Capital.com adapter (coverage 41% -> 96%), no network.
- 125 characterization tests for the orchestrator (coverage 52% -> 98%), pinning the
  candidate gates, open path, in-flight locks, trailing stops, reconcile and lifecycle.
- mypy type-checks `src/core`, `src/risk`, `src/execution` and the research/reporting modules
  (backtest engine, analysis, learn, reflect, shadow, reporting); blocking in CI.

### Changed
- `src/orchestrator.py` split (move-only) into mixins under `src/orchestration/` (reporting,
  helpers, reconciliation, exits); `python -m src.orchestrator` and all public names unchanged.
- `pyproject.toml`: full project metadata, coverage and mypy configuration, `requires-python >=3.12`.
- Test dependencies moved from `requirements.txt` to `requirements-dev.txt`.
- `docker-compose.yml`: services bind to 127.0.0.1 only; `POSTGRES_PASSWORD` is now required.
- Lint cleanup (unused imports, import order, `datetime.UTC`) outside the live trading path.

### Security
- Upgraded vulnerable pins flagged by pip-audit: requests 2.33.0, aiohttp 3.14.4,
  python-dotenv 1.2.2, streamlit 1.66.1, pillow 13.0.0. The audit job in CI is now blocking.

### Fixed
- `scripts/fetch_earnings_calendar.py` no longer replaces a good earnings calendar with an empty
  or partial one: a result with fewer than 50 entries keeps the old file (exit 1, the nightly job
  reports it), and the file is written atomically.
- `scripts/control.py`: an unreadable or corrupt control-state file no longer lets an operator
  command loosen safety. A transient read error made `--pause` rewrite the file and erase an
  engaged kill switch. Unreadable: only `--killswitch` proceeds; corrupt: `--pause`/`--resume`
  are refused (exit 4), `--killswitch`/`--reset` back up the exact bytes first. Binary garbage
  and deeply nested JSON count as corrupt.
- `--flatten` / `emergency_flatten.py`: an empty broker position list is re-read once and then
  reported as "nothing seen" (exit 3, warning) instead of the critical "flatten done" alert;
  exit codes documented.
- Gap study classifies filings by US/Eastern session time (winter filings were misclassified)
  and draws distinct placebo days (duplicates inflated n and t). Re-run published gap-study
  numbers. Alpaca news paging is bounded at 50 pages.
- Intraday gap study buckets bars by US/Eastern session (winter sessions were shifted an
  hour); both gap studies use a 15:00 ET after-hours threshold instead of 19:00 UTC.
  Re-run any winter-period results.
- Gap studies anchor after-close filings on the US/Eastern acceptance day; filings accepted
  after 17:30 ET (EDGAR dates them to the next business day) were measured one day late.
- Hypothesis learning: synonym matching now folds Turkish characters and accepts common
  inflection suffixes ("kırılım", "breakoutlar", "Boğa Bayrağı" map to their canonical setup);
  when setups from different groups appear, the first one in the text wins.
- Tax report: FX backfill picks the rate for the Zurich calendar day, matching the tax-year cut.
- Research modules: PEAD long-short ignored the `min_per_decile` gate; constant series produced
  t-stats around 1e16 from float noise (PEAD, event study); placebo comparison rebuilt the
  placebo SE as |mean/t| (zero when the mean is zero); target seeker annualised shrinking
  targets wrongly; edge_lab exposed an earnings filing at the open of its own (time-less)
  filed date, a look-ahead. Research is now visible from the next bar, which is what live
  trading sees in practice (filings arrive via the 23:30 Zurich maintenance run).
- `requirements.txt`: pin `lxml` (HTML parser for `pandas.read_html` in index history; fresh
  installs had none).
- `requirements.txt`: pin `pyarrow==25.0.1`; the unpinned transitive pyarrow needs numpy>=2 and
  broke dashboard tables on fresh installs.
- Tax report: the tax year was cut at UTC midnight while the report shows Zurich time; trades
  closed between 00:00 and 01:00/02:00 Zurich on 1 January landed in the previous year. Now cut
  at Europe/Zurich midnight.
- Tax report: `backfill_fx_rates` overwrote an FX rate recorded at trade time; it now only fills
  missing rates.
- Shadow store: one valid-JSON line with missing fields made `load()` raise and broke
  evaluate/stats/pending; such lines are now skipped with a warning.
- Hypothesis learning: distinct setups extracted from the same text window were merged as
  duplicates (shared entry text), silently dropping hypotheses and lowering `n_trials` for the
  deflated-Sharpe test; synonym aliases matched inside other words ("orb" in "forbes").
- Backtest engine: a stop or target touched inside the entry bar (fill at that bar's open)
  was ignored, so past backtests were optimistic; stop still wins ties. Re-run results used
  for strategy selection.
- Backtest engine: a position still open on the last bar crashed with `KeyError: 'close'`.
- An unreadable or corrupt control-state file now only blocks new entries (one critical alert,
  file left untouched) instead of liquidating all positions; only an explicit `engaged: true`
  request liquidates. Peak-rebase requests are consumed once; a plain `--reset` clears them.
- Realized PnL is converted from the instrument currency into the account currency before it
  updates equity and the daily/weekly loss counters (USD PnL was added 1:1 to CHF equity).
- Risk state (equity, peak, daily/weekly PnL, weekly trade count) persists in
  `data/risk_state.json`, so the drawdown full stop and loss limits see losses across restarts.
  After a drawdown kill, `scripts/control.py --reset "note" --rebase-peak` re-bases the peak once,
  with a critical alert; a plain `--reset` keeps the peak.
- Open positions' unrealized losses (broker-reported, per deal, losses only) now lower the equity
  the risk gates and sizing see; they can never raise it.
- The kill switch now survives crashes and restarts: its state is persisted to
  `data/control_state.json` (atomic writes; an unreadable file counts as engaged) and only
  `scripts/control.py --reset "note"` re-opens it. A restored kill switch makes no broker calls
  at startup and names any open positions that are now unmanaged.
- `scripts/control.py --killswitch`, `--pause` and `--resume` now reach the running bot within one
  tick. Previously they only wrote an alert line that nothing read.
- Live daily/weekly realized-PnL and trades-per-week counters never reset, so risk limits
  could reject every signal permanently. They now roll forward on ET trading day / ISO week,
  matching the backtest.
- A non-filled broker close was recorded as closed (ghost position, PnL ≈ 0 in the ledger).
  The local position is now kept unless the broker confirms the deal is gone; the realized
  exit price is used in that case.
- Failed time-exit closes are retried at most every 15 minutes, with one critical alert per
  ticker instead of one per scan.
- Lot sizes no longer carry float artefacts (`0.7000000000000001`) or under-round
  (`int(0.3 / 0.1) == 2`).
- Failed time-exit closes are no longer suppressed after a clock step-back, and a persisting
  failure re-alerts every 6 hours.
- Capital.com `close_position` reported FILLED whenever the DELETE returned HTTP 200, even if
  the deal confirmation said REJECTED (e.g. `MARKET_CLOSED`). It now returns REJECTED.
- Kill-switch flattening now raises a critical alert for every position the broker did not close.
- Unknown order outcomes (timeout, connection error, HTTP 5xx/408 after the request may have
  left) no longer lead to a resubmit: the order is treated as pending and the symbol is locked
  in-flight until the position appears or is ruled out. Previously a timed-out order could be
  opened twice.
- Permanent order rejections (halted, unknown instrument) no longer lock the symbol as in-flight.
- Close confirmations without an explicit ACCEPTED/DELETED status are verified against open
  positions instead of being assumed filled; a filled close without a price now uses the
  realized exit price instead of booking PnL 0. `_flatten` reports only confirmed closes.
- Used margin is computed with each instrument's margin rate instead of the default rate.
- Broker positions without a deal id are logged as errors (possible unmanaged exposure).
- The daily signal cap now resets on the ET trading day instead of the UTC date.
- Late-filled orders adopted after an in-flight timeout now count against the daily signal cap,
  send an entry notification and are no longer re-evaluated in the same tick.
- Entry fills confirmed without a price resolve the real entry price from the broker position
  (matched by deal id); if unresolved, no fake zero-slippage observation is recorded in the cost
  tracker, and the entry notification no longer crashes the scan tick. (Known gap: the trade
  record/classification of such an unresolved fill still shows zero entry slippage.)

## [0.2.0] - 2026-09-15

### Added
- Full implementation of the v0.2 specification (2026-09-05).
- Edge diagnostics, ATR trailing stop and an aggressive demo profile.
- News layer: historical EDGAR data, event studies and placebo controls.
- Intraday data accumulation, gap analysis and data-freshness monitoring.
- Shadow mode as the single legitimate answer to the multiple-testing problem.
- `earnings_drift` strategy, the first to pass the placebo test (shadow mode first).
- Survivorship-bias measurement and correction (+0.0466R per trade).
- Accounting-anomaly research, new data sources (broad universe, insider buys, short volume,
  13F institutional holdings, options flow) and a decision report with robustness tests.
- Target seeker and instrument scan for the monthly return target.
- Tax report, demo connection verifier, setup guides and key-entry scripts.
- Persistent alert ledger with CLI control (replaces Telegram).
- Venue trading hours, CHF account / USD instrument currency conversion.
- Service installation (runs continuously under launchd) and a `./ruki` launcher.
- Pre-flight check.

### Changed
- Exposure cap raised to 2.0x, then 3.0x by explicit owner decision; drawdown ladder widened 1.5x.
- `trend_breakout` and `earnings_miss` strategies disabled after measurement.
- Liquidity threshold re-measured: edge increases with liquidity (about 0.92% to 1.32% per month).

### Fixed
- `earnings_drift` produced no signals live, and its threshold could never be crossed.
- Both strategies ran with settings that were missing from the measurement.
- Session-boundary defects and an incident where the system stayed dead for a day.
- Drawdown ladder trap state that could make the system permanently halted.
- Three real defects found while connecting to the demo broker; a repeated bug is now locked by a test.
- Documented liquidity-threshold return figure was wrong.
