# Contributing

## Setup

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
cp .env.example .env   # fill in only what you need; never commit .env
```

`requirements.txt` holds pinned runtime dependencies; `requirements-dev.txt` adds test and lint tools.

## Checks

```bash
.venv/bin/ruff check .
.venv/bin/python -m pytest -m "not network" --cov=src
```

The suite needs no Postgres, Redis or network access. Tests marked `network` are skipped by default.
Do not run anything in `scripts/` unless you know it: some of them talk to a real broker.
Optional: `pre-commit install` to run lint and hygiene hooks on each commit.

## The three golden rules

These are enforced by tests; changes must not weaken them.

1. The risk engine sits at the end of the chain and has absolute veto power. The only way to open a
   position is `RiskDecision.approved`.
2. Nothing produced by Learn or Reflect goes live directly. It follows backtest, statistical
   threshold, then shadow mode.
3. The same `evaluate()` code runs in backtest, paper and live trading.

Also: all timestamps in business logic are tz-aware UTC.

## Commit style

- Imperative, concise subject line (for example `Fix drawdown ladder trap state`).
- Explain the why in the body for risk, exposure or strategy changes, including the measurement behind it.
- Keep commits small and logically separate; add tests with behavior changes.
- Do not change `config/*.yaml` risk or exposure parameters without a measured justification.
