#!/usr/bin/env bash
# Smoke test for the github-public microservice.
set -euo pipefail

BASE="${BASE:-http://localhost:8000}"

echo "== health"
curl -sS "$BASE/health" | python3 -m json.tool

echo
echo "== create repo"
curl -sS -X POST "$BASE/repos" \
  -H 'Content-Type: application/json' \
  -d "{\"name\":\"${1:-smoke-test-repo}\",\"visibility\":\"public\",\"local\":false}" \
  | python3 -m json.tool

echo
echo "== list repos"
curl -sS "$BASE/repos" | python3 -c 'import json,sys; [print(r["name"], r["visibility"]) for r in json.load(sys.stdin)["repos"]]'