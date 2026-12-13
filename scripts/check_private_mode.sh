#!/usr/bin/env bash
# Private mode check (Task 28, docs/security.md). Starts compose.yaml + compose.private.yaml as its
# own compose project on fresh volumes, then proves:
#   1. the worker has no route out (HTTPS to api.anthropic.com and a raw socket both fail);
#   2. api and worker refuse to start with LLM_PROVIDER=claude;
#   3. tests/integration/test_hardening.py passes against it (edge headers, no document text in
#      logs or DBOS tables, and the compose config checks).
# Usage: scripts/check_private_mode.sh        GPU=1 adds compose.gpu.yaml (the local LLM);
#        KEEP=1 leaves the stack up; PROJECT, EDGE_PORT, EDGE_NET_PREFIX, DOCINTEL_TAG override.
set -euo pipefail
cd "$(dirname "$0")/.."

P=${PROJECT:-docintel-private}
[ "$P" != docintel ] || { echo "refusing: docintel is the dev stack" >&2; exit 2; }
export EDGE_PORT=${EDGE_PORT:-8944} EDGE_NET_PREFIX=${EDGE_NET_PREFIX:-10.231.29}
export DOCINTEL_TAG=${DOCINTEL_TAG:-private}
unset LLM_PROVIDER PRIVATE_MODE
DC="docker compose -p $P -f compose.yaml ${GPU:+-f compose.gpu.yaml} -f compose.private.yaml"
fail() { echo "FAIL: $*" >&2; exit 1; }
cleanup() { [ -n "${KEEP:-}" ] || $DC down -v --remove-orphans >/dev/null 2>&1 || true; }
trap cleanup EXIT

$DC down -v --remove-orphans >/dev/null 2>&1 || true
make --no-print-directory up COMPOSE="$DC"

echo "== 1. the worker has no route out"
if $DC exec -T worker python -c "import urllib.request; urllib.request.urlopen('https://api.anthropic.com', timeout=5)" 2>/dev/null; then
  fail "worker reached https://api.anthropic.com"
fi
if $DC exec -T worker python -c "import socket; socket.create_connection(('1.1.1.1', 443), timeout=5)" 2>/dev/null; then
  fail "worker opened a TCP connection to 1.1.1.1:443"
fi
echo "ok: no HTTPS, no raw socket"

echo "== 2. LLM_PROVIDER=claude is refused"
for svc in worker api; do
  if out=$(LLM_PROVIDER=claude timeout 120 $DC run --rm --no-deps -T "$svc" 2>&1); then
    fail "$svc started with LLM_PROVIDER=claude"
  fi
  grep -q "PRIVATE_MODE forbids cloud LLM providers" <<<"$out" || fail "$svc stopped for another reason: $out"
  echo "ok: $svc refuses to start"
done

echo "== 3. hardening tests against this stack"
email="private-check-$(date +%s)@docintel.local"
pw=$(head -c 18 /dev/urandom | base64 | tr -d '/+=\n')
printf '%s\n%s\n' "$pw" "$pw" | $DC exec -T api python -m docintel.cli create-user --email "$email" --role admin >/dev/null
(cd services/core && DOCINTEL_EDGE_URL="https://localhost:$EDGE_PORT" DOCINTEL_STACK_PROJECT="$P" \
  DOCINTEL_STACK_EMAIL="$email" DOCINTEL_STACK_PASSWORD="$pw" \
  env -u PYTHONPATH uv run pytest tests/integration/test_hardening.py -v -p no:cacheprovider)
echo "PASS: private mode"
