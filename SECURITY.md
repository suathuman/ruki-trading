# Security Policy

## Not financial advice

Ruki is a research and education project. Nothing here is investment advice. Trading,
especially leveraged CFDs, can lose all of your capital. Use at your own risk.

## Handling of secrets

- API keys and credentials live only in `.env`, which is git-ignored and excluded from Docker images
  (`.dockerignore`). `.env.example` contains placeholders only.
- Runtime data (`data/`) and logs (`logs/`) are never committed.
- Pre-commit runs `detect-private-key`; CI runs `pip-audit` on pinned dependencies.
- `docker-compose.yml` binds Postgres, Redis and the dashboard to `127.0.0.1` and requires
  `POSTGRES_PASSWORD` to be set explicitly.
- Use demo or paper accounts while testing.

## Reporting a vulnerability

Please use GitHub's private vulnerability reporting (Security tab, "Report a vulnerability")
rather than a public issue. Do not include real credentials in a report. If you find a
committed secret, report it privately so it can be revoked and the history cleaned.
