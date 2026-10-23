#!/usr/bin/env bash
# Script para backup automatico do PostgreSQL via Docker Compose
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
BACKUP_DIR="${BACKUP_DIR:-$PROJECT_ROOT/backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"

mkdir -p "$BACKUP_DIR"

cd "$PROJECT_ROOT"

# Carrega variaveis do .env se existir
if [ -f .env ]; then
    set -a
    # shellcheck disable=SC1091
    . ./.env
    set +a
fi

POSTGRES_USER="${POSTGRES_USER:-vakynix_music}"
POSTGRES_DB="${POSTGRES_DB:-vakynix_music}"
TIMESTAMP="$(date +'%Y%m%d_%H%M%S')"
BACKUP_FILE="$BACKUP_DIR/${POSTGRES_DB}_${TIMESTAMP}.sql.gz"

echo "[INFO] Iniciando backup do banco de dados '$POSTGRES_DB'..."

if ! docker compose ps postgres | grep -q "postgres"; then
    echo "[ERRO] Container do PostgreSQL nao esta em execucao." >&2
    exit 1
fi

docker compose exec -T postgres pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB" | gzip > "$BACKUP_FILE"

echo "[SUCCESS] Backup concluido com sucesso:"
echo "          Arquivo: $BACKUP_FILE"
echo "          Tamanho: $(du -h "$BACKUP_FILE" | cut -f1)"

# Limpeza de backups antigos
echo "[INFO] Removendo backups mais antigos que $RETENTION_DAYS dias..."
find "$BACKUP_DIR" -name "${POSTGRES_DB}_*.sql.gz" -type f -mtime +"$RETENTION_DAYS" -delete
echo "[SUCCESS] Rotina de backup finalizada."
