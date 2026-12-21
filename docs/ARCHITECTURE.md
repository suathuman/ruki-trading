# Architecture

Ruki is a Python 3.12 trading bot for stock CFDs on Capital.com. It currently runs against a
demo account (`--env demo`). Code comments are Turkish (ASCII); this document is English.

## 1. Runtime processes

Three launchd user agents (`com.ruki.*.plist`, installed by `scripts/install_service.sh`) run
from the repo root:

| Job | Command | Schedule | Notes |
|---|---|---|---|
| trader | `python -m src.orchestrator --env demo` | `RunAtLoad` + `KeepAlive` | Restarted unconditionally, also after a clean exit (a clean exit once left the bot dead for a trading day). Throttled against restart loops. |
| maintenance | `scripts/daily_maintenance.py` | nightly, 23:30 local | Refreshes market, filing and options data. Each step runs with its own timeout; a failed step does not stop the rest. |
| spreads | `scripts/collect_spreads.py` | every 15 min | Records broker spreads; past spreads cannot be fetched later. |

The trader keeps running after a kill switch: it stops trading but keeps reconciling, writing
the heartbeat and reporting status. A dead process would report nothing.

Operators talk to the running bot through files, not signals: `scripts/control.py` writes
`data/control_state.json` (section 5); `scripts/status.py` and `scripts/check_health.py` read
state; `scripts/emergency_flatten.py` closes positions out of band.

## 2. The tick loop

`src/orchestrator.py` defines `Orchestrator(ReportingMixin, HelpersMixin, ReconciliationMixin,
ExitsMixin)`; the mixins live in `src/orchestration/` (`reporting`, `helpers`,
`reconciliation`, `exits`).

Startup (`run()`): learn the account currency, connect the broker, start the market-data stream,
recover positions (before the first reconcile, otherwise broker positions would look like
ghosts), notify, then tick every 5 seconds.

`_run_one_tick()` wraps `_tick()`. Transient errors (network, timeout, 5xx) are counted and 12
in a row trigger the kill switch; any other exception triggers it immediately.

```mermaid
flowchart TD
    A[heartbeat + watchdog beat] --> B[sync control file<br/>KillSwitch.sync]
    B --> C[refresh earnings calendar]
    C --> D{reconcile due?}
    D -- yes --> E[reconcile with broker]
    D -- no --> F
    E --> F[account health check]
    F --> G{kill switch engaged?}
    G -- yes --> Z[monitor only]
    G -- no --> H[scan: on window open,<br/>else every scan interval]
    H --> I{market open?}
    I -- no --> Z
    I -- yes --> J[maintain trailing stops]
    J --> K[close time-expired positions]
    K --> L[evaluate candidates]
    L --> M[strategies -> aggregator -> cost filter<br/>-> risk veto -> FX sizing]
    M --> N[open position -> order manager -> broker]
```

- Reconcile runs before any trading: signals are meaningless if local state is wrong.
- Trailing stops and time exits run before new entries. Capital.com stock CFDs have no
  broker-side trailing stop, so the bot trails itself; the time exit mirrors the backtest engine.
- Risk state (equity, peak, daily/weekly realized PnL, trades this week) is persisted by
  `src/risk/state_store.py`. A corrupt file starts from config with a critical alert; the bot
  never invents numbers.

## 3. Package map

"Live" means statically reachable from `src.orchestrator` (AST walk, function-level imports
included).

| Package | Role | Live |
|---|---|---|
| `core` | Shared types (`Signal`, `MarketContext`, `Direction`, ...) | yes |
| `config` | Strict pydantic schema and YAML loader; validates risk invariants | yes |
| `utils` | Time helpers | yes (`session_lookup` offline) |
| `data` | Candles, scanner, universe, calendar, fundamentals, insider, news, FX, quality, streaming | yes, except index history, institutional, options flow, short volume, XBRL facts, historical EDGAR, Alpaca news |
| `features` | Indicators, `decision_frame`, regime, relative strength, structure | yes |
| `signals` | Aggregator, calibration | yes |
| `strategies` | `base` + core_portfolio, earnings_drift, earnings_miss, insider_cluster, mean_reversion, momentum_rank, news_reaction, trend_breakout | yes |
| `risk` | Risk engine (veto), limits, sizing, leverage ladder, margin, blackout, kill switch, state store | yes |
| `cost` | Cost model and filter, realized cost | yes (`venues` offline) |
| `execution` | Capital.com, Alpaca and mock brokers, order manager, reconciler, stores, FX bridge, rate limit, venue hours | yes |
| `db` | SQLAlchemy models and session | yes |
| `monitoring` | Alerts, metrics, status | partly (dashboard, data health, healthcheck offline) |
| `backtest` | Engine, metrics, walk-forward; `paper_engine` is the live position book | imported |
| `reflect` | Post-trade analysis; live uses only rationale sealing and snapshots | imported |
| `orchestration` | The four mixins | yes |
| `analysis` | Research: anomalies, edge lab, event study, gap study, PEAD, signal lab, target seeker | no |
| `learn` | Hypothesis pipeline: ingest, extract, dedupe, validate, detector generation | no |
| `shadow` | Shadow-signal recorder and store | no |
| `reporting` | Swiss tax report | no |

## 4. Data flow

```mermaid
flowchart LR
    P[Alpaca / yfinance /<br/>SEC EDGAR / XBRL] --> M[nightly maintenance]
    M --> DB[(Postgres)]
    DB --> C[_build_context<br/>daily candles]
    C --> F[decision_frame<br/>features shifted 1 bar]
    F --> S[strategies]
    S --> AG[aggregator]
    AG --> CF[cost filter]
    CF --> R[risk engine<br/>+ FX bridge]
    R --> EX[execution<br/>Capital.com / mock]
    EX --> ST[trade / position stores]
    ST --> DB
    ST -. reconcile .-> EX
```

- **Ingest.** Nightly scripts write candles, filings, insider data, earnings calendar and options
  snapshots to Postgres (`src/db/models.py`). Live quotes come from the Capital.com WebSocket.
- **Context.** `_build_context` needs at least 220 daily bars, builds `decision_frame` and takes
  the last row. Every indicator is shifted by one bar, so no value depends on an unclosed bar
  (enforced by tests).
- **Decision.** Strategies emit signals, the aggregator merges them, the cost filter checks
  spread and cost, `risk.evaluate` is the absolute veto, sizing converts to account currency.
- **Execution.** The order manager submits through the `Broker` interface, tracks in-flight
  orders and records fills, including late fills, in the trade and position stores.

## 5. Safety design

- **Kill switch** (`src/risk/killswitch.py`). Triggers: manual, drawdown, feed loss, reconcile
  mismatch, uncaught exception, watchdog (main loop silent for 60 s). Fixed order: reject new
  orders, cancel open orders, close leveraged positions, critical alert.
- **No automatic recovery.** State is written atomically to `data/control_state.json` before
  liquidation. An engaged switch survives restarts, and nothing is sent to the broker at startup.
  Re-enabling needs `control.py --reset "note"`.
- **Fail-safe.** An unreadable or corrupt control file blocks new entries only. It never
  liquidates, and the block lifts once the file is readable again.
- **Operator pause** (`--pause` / `--resume`) is separate from the reconciler's automatic pause.
- **Risk limits.** Per-trade risk, daily and weekly loss, maximum drawdown. The schema enforces
  `risk_per_trade <= daily <= weekly <= max_drawdown`. A drawdown ladder lowers leverage as
  drawdown deepens. Counters persist across restarts.
- **FX.** Risk is in account currency, stops in instrument currency. An unknown rate skips the
  trade; the bot never assumes 1.0.
- **Reconciliation.** The broker is the source of truth. Local and broker positions are
  compared every 60 s; discrepancies auto-pause, and unrecoverable cases escalate to a human.

## 6. Testing

- `pytest` with `--strict-markers`; tests marked `network` are excluded in CI. Brokers and HTTP
  are faked.
- Look-ahead tests mutate future bars and assert past decisions do not change
  (`tests/test_no_lookahead.py` and the characterization suites).
- Characterization tests pin behavior before refactors (orchestrator, backtest, research and
  data modules); strict `xfail` marks a known bug until it is fixed.
- Safety paths have behavioral tests: kill switch persistence, control fail-safe, reconcile,
  position recovery, restart rehearsal, in-flight orders, late fills, trailing stops, FX sizing.
- CI (`.github/workflows/ci.yml`): `ruff check .`, scoped `mypy` (core, risk, execution and the
  research/reporting modules), `pytest -m "not network"` with a 70% coverage floor, and a
  `pip-audit` job.

## 7. Known gaps

- A database outage is not alerted: `_build_context` skips symbols silently and the scan reports
  zero candidates. A reviewed fix (outage alert, stale-candle guard) is held for the next
  attended restart.
- The market-data WebSocket drops idle connections after about 60 s; a reviewed keepalive fix
  is held as well.
- The risk ledger starts from the configured equity, not the broker balance.
