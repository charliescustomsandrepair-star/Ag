#!/usr/bin/env sh
# Pull the local LLM model into the Ollama service volume.
# Idempotent: `ollama pull` on an already-downloaded model only verifies
# the manifest, so re-running this script is cheap.
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$ROOT"

MODEL="${OLLAMA_MODEL:-huihui_ai/qwen2.5-coder-abliterate:14b}"

if ! docker info >/dev/null 2>&1; then
  echo "Docker daemon unavailable; skipped model pull for $MODEL"
  exit 0
fi

# Make sure the ollama service is up before pulling.
docker compose up -d ollama >/dev/null

# Wait for the Ollama API inside the container to answer.
attempt=0
until docker compose exec -T ollama ollama list >/dev/null 2>&1; do
  attempt=$((attempt + 1))
  if [ "$attempt" -ge 30 ]; then
    echo "Ollama service did not become ready; model $MODEL not pulled" >&2
    exit 1
  fi
  sleep 2
done

echo "Pulling local LLM model $MODEL (no-op if already downloaded)..."
docker compose exec -T ollama ollama pull "$MODEL"
echo "Local LLM model ready: $MODEL"
