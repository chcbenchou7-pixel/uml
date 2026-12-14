#!/usr/bin/env bash
# Smoke test for the github-public microservice.
#
#   BASE=http://localhost:8000 OWNER=alice TOKEN=ghp_... ./test_api.sh my-test-repo
#
# OWNER/TOKEN are optional — omit them to act as the server's own gh login.
set -euo pipefail

BASE="${BASE:-http://localhost:8000}"
NAME="${1:-smoke-test-repo}"
OWNER="${OWNER:-}"
TOKEN="${TOKEN:-}"
AUTH=""
if [ -n "$OWNER" ]; then
  AUTH="\"owner\":\"$OWNER\",\"token\":\"$TOKEN\""
fi

j() { python3 -m json.tool; }

echo "== health"
curl -sS "$BASE/health" | j

echo
echo "== create repo ${OWNER:+(as $OWNER)}"
curl -sS -X POST "$BASE/repos" \
  -H 'Content-Type: application/json' \
  -d "{\"name\":\"$NAME\",\"visibility\":\"public\"$AUTH}" | j

echo
echo "== list repos"
Q=""
[ -n "$OWNER" ] && Q="?owner=$OWNER&limit=10"
curl -sS "$BASE/repos$Q" \
  | python3 -c 'import json,sys; [print(" ", r["name"], r["visibility"]) for r in json.load(sys.stdin).get("repos", [])]'

echo
echo "== push an inline archive (stateless mode)"
TMP="$(mktemp -d)"
printf 'hello from smoke test\n' > "$TMP/hello.txt"
printf '# smoke\n' > "$TMP/README.md"
( cd "$TMP" && zip -qr /tmp/smoke.zip . )
python3 - "$BASE" "$NAME" "$OWNER" <<'PY'
import base64, json, sys, urllib.request
base, name, owner = sys.argv[1], sys.argv[2], sys.argv[3]
b64 = base64.b64encode(open('/tmp/smoke.zip', 'rb').read()).decode()
repo = f"{owner}/{name}" if owner else name
body = json.dumps({"archive": b64, "repo": repo,
                   "message": "test: smoke push", "branch": "main"}).encode()
d = json.load(urllib.request.urlopen(urllib.request.Request(
    f"{base}/repos/push", body, {"Content-Type": "application/json"})))
print("  pushed:", d.get("pushed"))
for s in d.get("steps", []):
    print(f"   rc={s['rc']} {s['cmd']}")
PY
rm -rf "$TMP" /tmp/smoke.zip

echo
echo "== validation (expect 400)"
curl -sS -o /dev/null -w '  no name    -> %{http_code}\n' -X POST "$BASE/repos" -d '{}'
curl -sS -o /dev/null -w '  bad vis    -> %{http_code}\n' -X POST "$BASE/repos" -d '{"name":"x","visibility":"secret"}'
curl -sS -o /dev/null -w '  bad push   -> %{http_code}\n' -X POST "$BASE/repos/push" -d '{"path":"/tmp"}'