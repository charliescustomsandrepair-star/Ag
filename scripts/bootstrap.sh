#!/usr/bin/env sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$ROOT"

if [ ! -f .env ]; then
  cp .env.example .env
  echo "Created .env from .env.example."
fi

if ! grep -q '^KAI9000_API_TOKEN=.' .env; then
  token=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
  temp_file=$(mktemp)
  awk -v token="$token" '
    BEGIN { FS = OFS = "=" }
    $1 == "KAI9000_API_TOKEN" {
      printf "KAI9000_API_TOKEN=%s\n", token
      found = 1
      next
    }
    { print }
    END {
      if (!found) printf "KAI9000_API_TOKEN=%s\n", token
    }
  ' .env > "$temp_file"
  cat "$temp_file" > .env
  rm -f "$temp_file"
  echo "Generated KAI9000_API_TOKEN and saved it in .env."
fi

mkdir -p data workspace
python3 -m unittest discover -s tests -v

set -a
. ./.env
set +a

DOCKER_GID=$(python3 -c 'import os, stat; print(os.stat("/var/run/docker.sock").st_gid)' 2>/dev/null || echo 0)
export DOCKER_GID

docker compose config >/dev/null
if docker info >/dev/null 2>&1; then
  echo "Docker daemon: available"
  docker compose up -d --build
  # Provision the local LLM model (idempotent; no API key required).
  ./scripts/pull_model.sh
else
  echo "Docker daemon: unavailable; skipped container startup"
fi

./scripts/verify.sh
