# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Commit messages in the history are written in Turkish; entries below are summarized in English.

## [Unreleased]

### Added
- GitHub Actions CI (ruff, pytest with coverage gate, non-blocking mypy and pip-audit).
- `requirements-dev.txt`, `.pre-commit-config.yaml`, `.dockerignore`.
- `CONTRIBUTING.md`, `SECURITY.md`, this changelog.

### Changed
- `pyproject.toml`: full project metadata, coverage and mypy configuration, `requires-python >=3.12`.
- Test dependencies moved from `requirements.txt` to `requirements-dev.txt`.
- `docker-compose.yml`: services bind to 127.0.0.1 only; `POSTGRES_PASSWORD` is now required.
- Lint cleanup (unused imports, import order, `datetime.UTC`) outside the live trading path.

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
