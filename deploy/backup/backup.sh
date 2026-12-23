#!/usr/bin/env bash
# Back up the database (pg_dump) and the uploaded documents (tar.gz of the attachments volume).
# Run from the folder with the compose file. For the server stack:
#   COMPOSE_FILE=docker-compose.prod.yml ./backup.sh
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-./deploy/backup/dumps}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-30}"
POSTGRES_DB="${POSTGRES_DB:-qistarah_inventory}"
POSTGRES_USER="${POSTGRES_USER:-qistarah}"
COMPOSE_SERVICE="${COMPOSE_SERVICE:-postgres}"
BACKEND_SERVICE="${BACKEND_SERVICE:-backend}"

mkdir -p "$BACKUP_DIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_FILE="$BACKUP_DIR/qistarah_inventory_${STAMP}.dump"
DOCS_FILE="$BACKUP_DIR/qistarah_attachments_${STAMP}.tar.gz"

docker compose exec -T "$COMPOSE_SERVICE" pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc > "$OUT_FILE"
if [ ! -s "$OUT_FILE" ]; then
  echo "pg_dump produced an empty file: $OUT_FILE" >&2
  rm -f "$OUT_FILE"
  exit 1
fi

docker compose exec -T "$BACKEND_SERVICE" tar czf - -C /app/data attachments > "$DOCS_FILE"

if command -v sha256sum >/dev/null 2>&1; then
  sha256sum "$OUT_FILE" > "${OUT_FILE}.sha256"
  sha256sum "$DOCS_FILE" > "${DOCS_FILE}.sha256"
fi

find "$BACKUP_DIR" -type f \( -name "qistarah_inventory_*.dump*" -o -name "qistarah_attachments_*.tar.gz*" \) \
  -mtime +"$RETENTION_DAYS" -delete
echo "Backup created: $OUT_FILE"
echo "Documents backup: $DOCS_FILE"
# Restore documents: docker compose exec -T backend tar xzf - -C /app/data < <documents file>
