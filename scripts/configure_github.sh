#!/usr/bin/env sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$ROOT"

if [ -f .env ]; then
  set -a
  . ./.env
  set +a
fi

if ! command -v gh >/dev/null 2>&1; then
  echo "FAIL: gh CLI is not installed"
  exit 1
fi
if ! gh auth status >/dev/null 2>&1; then
  echo "FAIL: gh is not authenticated"
  exit 1
fi

repo=${GITHUB_REPOSITORY:-$(gh repo view --json nameWithOwner -q .nameWithOwner)}
export GITHUB_REPOSITORY="$repo"

if [ -n "${KAI9000_WEBHOOK_URL:-}" ]; then
  printf '%s' "$KAI9000_WEBHOOK_URL" | gh secret set KAI9000_WEBHOOK_URL --repo "$repo"
  echo "PASS: configured GitHub Actions secret KAI9000_WEBHOOK_URL"
else
  echo "MISSING: KAI9000_WEBHOOK_URL - public HTTPS POST /tasks endpoint for GitHub Actions"
fi

if [ -n "${KAI9000_API_TOKEN:-}" ]; then
  printf '%s' "$KAI9000_API_TOKEN" | gh secret set KAI9000_API_TOKEN --repo "$repo"
  echo "PASS: configured GitHub Actions secret KAI9000_API_TOKEN"
else
  echo "MISSING: KAI9000_API_TOKEN - bearer token required by the task API"
fi

if [ -n "${GITHUB_WEBHOOK_SECRET:-}" ]; then
  printf '%s' "$GITHUB_WEBHOOK_SECRET" | gh secret set GITHUB_WEBHOOK_SECRET --repo "$repo"
  echo "PASS: configured GitHub webhook secret"
else
  echo "MISSING: GITHUB_WEBHOOK_SECRET - HMAC-SHA256 secret for POST /webhooks/github"
fi

echo "GitHub Actions workflow and repository $repo are ready for repository dispatch."
