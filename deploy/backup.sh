#!/usr/bin/env bash
# Günlük yedekleme (Bölüm 20.3)
#   - PostgreSQL dump
#   - işlem geçmişi CSV (vergi ve analiz için, Bölüm 21.3)
#
# crontab:  0 2 * * * /opt/ruki/deploy/backup.sh
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-/opt/ruki/backups}"
KEEP_DAYS="${KEEP_DAYS:-30}"
STAMP="$(date -u +%Y%m%d_%H%M%S)"
mkdir -p "$BACKUP_DIR"

echo "[$(date -uIs)] PostgreSQL dump..."
docker exec ruki-postgres pg_dump -U "${POSTGRES_USER:-ruki}" -d "${POSTGRES_DB:-ruki}" \
  | gzip > "$BACKUP_DIR/ruki_${STAMP}.sql.gz"

echo "[$(date -uIs)] islem gecmisi CSV (vergi formati)..."
docker exec ruki-postgres psql -U "${POSTGRES_USER:-ruki}" -d "${POSTGRES_DB:-ruki}" -c "\
COPY (SELECT timestamp_open, timestamp_close, ticker, direction, size, \
entry_price, exit_price, pnl_usd, realized_spread_usd, environment \
FROM trades WHERE timestamp_close IS NOT NULL ORDER BY timestamp_close) \
TO STDOUT WITH CSV HEADER" > "$BACKUP_DIR/trades_${STAMP}.csv"

find "$BACKUP_DIR" -name 'ruki_*.sql.gz' -mtime "+${KEEP_DAYS}" -delete
find "$BACKUP_DIR" -name 'trades_*.csv'  -mtime "+${KEEP_DAYS}" -delete

echo "[$(date -uIs)] tamam: $BACKUP_DIR"
ls -lh "$BACKUP_DIR" | tail -4
