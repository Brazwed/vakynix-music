#!/usr/bin/env sh
set -eu

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
cd "$ROOT_DIR"

if [ ! -f .env ]; then
  echo "ERRO: .env não encontrado. Copie .env.example para .env." >&2
  exit 1
fi

if [ ! -f data/music_children.json ]; then
  echo "ERRO: data/music_children.json não encontrado." >&2
  echo "Copie data/music_children.docker.example.json para data/music_children.json e configure os segredos." >&2
  exit 1
fi

if [ ! -f lavalink/.secrets/youtube-oauth.yml ]; then
  echo "Aviso: OAuth do YouTube não configurado; criando arquivo vazio opcional."
  mkdir -p lavalink/.secrets
  : > lavalink/.secrets/youtube-oauth.yml
  chmod 644 lavalink/.secrets/youtube-oauth.yml
fi

PYTHON="${PYTHON:-$(command -v python3 || command -v python)}"
"$PYTHON" - <<'PY'
import json
import re
import sys
from pathlib import Path

def read_env(path):
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("'").strip('"')
    return values

env = read_env(Path(".env"))
required = [
    "DISCORD_TOKEN",
    "POSTGRES_PASSWORD",
    "LAVALINK_PASSWORD",
    "YT_CIPHER_PASSWORD",
    "FILHO_LAVALINK_PASSWORD",
    "MIKU_DISCORD_TOKEN",
]
missing = [key for key in required if not env.get(key) or env[key].startswith(("CHANGE_ME", "REPLACE_ME"))]
if missing:
    print("ERRO: configure as variáveis obrigatórias no .env: " + ", ".join(missing), file=sys.stderr)
    sys.exit(1)

if env["FILHO_LAVALINK_PASSWORD"] != env["LAVALINK_PASSWORD"]:
    print("ERRO: FILHO_LAVALINK_PASSWORD precisa ser igual a LAVALINK_PASSWORD.", file=sys.stderr)
    sys.exit(1)

children_path = Path("data/music_children.json")
try:
    children = json.loads(children_path.read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError) as exc:
    print(f"ERRO: data/music_children.json inválido: {exc}", file=sys.stderr)
    sys.exit(1)

if not isinstance(children, list) or not children:
    print("ERRO: data/music_children.json precisa conter uma lista com pelo menos uma filha.", file=sys.stderr)
    sys.exit(1)

seen_ids, seen_secrets = set(), set()
for i, child in enumerate(children):
    if not isinstance(child, dict):
        print(f"ERRO: item {i} em music_children.json não é um objeto.", file=sys.stderr)
        sys.exit(1)
    child_id = str(child.get("id", "")).strip()
    secret = str(child.get("secret", "")).strip()
    token_env = str(child.get("discord_token_env", "")).strip()
    if not child_id or child_id in seen_ids:
        print(f"ERRO: id de filha vazio ou duplicado no item {i}.", file=sys.stderr)
        sys.exit(1)
    if len(secret) < 32 or re.match(r"(?i)^(replace|change|example|your[_-])", secret):
        print(f"ERRO: secret HMAC da filha {child_id} precisa ser único e ter pelo menos 32 caracteres aleatórios.", file=sys.stderr)
        sys.exit(1)
    if secret in seen_secrets:
        print(f"ERRO: secret HMAC repetido para a filha {child_id}.", file=sys.stderr)
        sys.exit(1)
    if not token_env or not env.get(token_env):
        print(f"ERRO: variável de token {token_env or '(vazia)'} da filha {child_id} não está preenchida no .env.", file=sys.stderr)
        sys.exit(1)
    seen_ids.add(child_id)
    seen_secrets.add(secret)

print("Configuração básica validada.")
PY

echo "Validando Compose..."
docker compose config --quiet
echo "OK: configuração Docker Compose válida."
