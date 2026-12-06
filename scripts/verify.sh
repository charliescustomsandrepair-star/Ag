#!/usr/bin/env sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$ROOT"

failures=0

check_pass() {
  printf 'PASS: %s\n' "$1"
}

check_fail() {
  printf 'FAIL: %s\n' "$1"
  failures=$((failures + 1))
}

python3 -m compileall -q kai9000 tests && check_pass "Python bytecode compilation" || check_fail "Python bytecode compilation"
python3 -m unittest discover -s tests -v && check_pass "Unit tests" || check_fail "Unit tests"
sh -n scripts/*.sh && check_pass "Shell script syntax" || check_fail "Shell script syntax"
docker compose config >/dev/null 2>&1 && check_pass "Docker Compose configuration" || check_fail "Docker Compose configuration"

if docker info >/dev/null 2>&1; then
  check_pass "Docker daemon"
else
  check_fail "Docker daemon"
fi

if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
  check_pass "GitHub CLI authentication"
else
  check_fail "GitHub CLI authentication"
fi

if [ -f .env ]; then
  set -a
  . ./.env
  set +a
fi

if [ -n "${LLM_BASE_URL:-}" ]; then
  check_pass "Local LLM endpoint (LLM_BASE_URL) - no API key required"
elif [ -n "${LLM_API_KEY:-}" ] || [ -n "${GROQ_API_KEY:-}" ]; then
  check_pass "LLM provider API key"
else
  printf 'MISSING: set LLM_BASE_URL for a local LLM (default stack) or LLM_API_KEY/GROQ_API_KEY for a hosted provider\n'
fi

if [ -n "${KAI9000_API_TOKEN:-}" ]; then
  check_pass "KAI9000_API_TOKEN configured"
else
  printf 'MISSING: KAI9000_API_TOKEN - required to authenticate task API requests\n'
fi

if [ -n "${COOLIFY_WEBHOOK_URL:-}" ] || {
  [ -n "${COOLIFY_API_TOKEN:-}" ] &&
  [ -n "${COOLIFY_API_URL:-}" ] &&
  [ -n "${COOLIFY_APPLICATION_UUID:-}" ]
}; then
  check_pass "Coolify deployment integration"
else
  printf 'OPTIONAL: Configure COOLIFY_WEBHOOK_URL or COOLIFY_API_TOKEN, COOLIFY_API_URL, and COOLIFY_APPLICATION_UUID\n'
fi

if [ -n "${GITHUB_WEBHOOK_SECRET:-}" ]; then
  check_pass "GitHub webhook signature secret"
else
  printf 'OPTIONAL: GITHUB_WEBHOOK_SECRET is required only when using POST /webhooks/github\n'
fi

if [ -n "${KAI9000_WEBHOOK_URL:-}" ]; then
  check_pass "KAI9000_WEBHOOK_URL configured"
else
  printf 'OPTIONAL: KAI9000_WEBHOOK_URL is the public HTTPS POST /tasks endpoint for GitHub Actions\n'
fi

if [ "$failures" -ne 0 ]; then
  printf 'Verification failures: %s\n' "$failures"
  exit 1
fi

echo "Local verification passed."
