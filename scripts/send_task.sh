#!/usr/bin/env sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$ROOT"
if [ -f .env ]; then
  set -a
  . ./.env
  set +a
fi

URL=${KAI9000_URL:-http://localhost:9000/tasks}
INTENT=${1:-"Research the repository and implement the next required improvements"}
REPOSITORY=${KAI9000_REPOSITORY:-}

if [ "$#" -gt 0 ] && { [ "${1#http://}" != "$1" ] || [ "${1#https://}" != "$1" ] ; }; then
  URL=$1
  shift
  INTENT=${*:-"Research the repository and implement the next required improvements"}
elif [ "$#" -gt 0 ]; then
  INTENT=$*
fi

if [ -n "$REPOSITORY" ]; then
  PAYLOAD=$(python3 -c 'import json,sys; print(json.dumps({"intent": sys.argv[1], "repository": sys.argv[2]}))' "$INTENT" "$REPOSITORY")
else
  PAYLOAD=$(python3 -c 'import json,sys; print(json.dumps({"intent": sys.argv[1]}))' "$INTENT")
fi

if [ -z "${KAI9000_API_TOKEN:-}" ]; then
  echo "FAIL: KAI9000_API_TOKEN is missing; run scripts/bootstrap.sh first" >&2
  exit 1
fi

curl -fsS -X POST \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $KAI9000_API_TOKEN" \
  -d "$PAYLOAD" "$URL"
