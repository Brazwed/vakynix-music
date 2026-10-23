#!/usr/bin/env bash
# Script para restaurar backup do PostgreSQL via Docker Compose
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

if [ $# -lt 1 ]; then
    echo "Uso: $0 <caminho_para_arquivo_de_backup.sql[.gz]> [-y]"
    exit 1
fi

BACKUP_FILE="$1"
FORCE="${2:-}"

if [ ! -f "$BACKUP_FILE" ]; then
    echo "[ERRO] Arquivo de backup nao encontrado: $BACKUP_FILE" >&2
    exit 1
fi

cd "$PROJECT_ROOT"

if [ -f .env ]; then
    set -a
    # shellcheck disable=SC1091
    . ./.env
    set +a
fi

POSTGRES_USER="${POSTGRES_USER:-vakynix_music}"
POSTGRES_DB="${POSTGRES_DB:-vakynix_music}"

if ! docker compose ps postgres | grep -q "postgres"; then
    echo "[ERRO] Container do PostgreSQL nao esta em execucao." >&2
    exit 1
fi

if [ "$FORCE" != "-y" ]; then
    echo "[AVISO] Esta operacao ira restaurar os dados no banco '$POSTGRES_DB'."
    echo "[AVISO] Tabelas e registros atuais serao substituidos pelo conteudo do backup."
    read -rp "Deseja continuar? (digite 'sim' para prosseguir): " CONFIRM
    if [ "$CONFIRM" != "sim" ]; then
        echo "Operacao cancelada pelo usuario."
        exit 0
    fi
fi

echo "[INFO] Restaurando banco de dados a partir de $BACKUP_FILE..."
if [[ "$BACKUP_FILE" == *.gz ]]; then
    gzip -dc "$BACKUP_FILE" | docker compose exec -T postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"
else
    docker compose exec -T postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" < "$BACKUP_FILE"
fi

echo "[SUCCESS] Restauracao concluida com sucesso."
