#!/usr/bin/env bash
# V1.1 Discovery live-data check. Run inside an isolated GitHub Codespace on branch
# claude/project-thread-89gswp. Read-only: no trading, no signing, no production access.
#
#   bash research/multichain_discovery/live_test/run_live_check.sh setup
#   bash research/multichain_discovery/live_test/run_live_check.sh hl  <HL_WALLET_0x...>
#   bash research/multichain_discovery/live_test/run_live_check.sh sol <SOL_WALLET> [<SOL_WALLET> ...]
#   bash research/multichain_discovery/live_test/run_live_check.sh check-helius   (no RPC call)
#   bash research/multichain_discovery/live_test/run_live_check.sh summary
#   bash research/multichain_discovery/live_test/run_live_check.sh cleanup
set -euo pipefail
set +x  # never trace: commands could contain the Helius URL

ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"
VENV=/tmp/discovery-venv
PY="$VENV/bin/python"
CHECK="research/multichain_discovery/live_test/live_check.py"
PG_NAME=discovery-scratch-pg
PG_PORT=55432
export DISCOVERY_LIVE_DIR=/tmp/discovery-live

# Throwaway local database only (never production). Non-secret test values from ci.yml.
export APP_NAME=fastapi-production-starter ENVIRONMENT=test DEBUG=false
export BACKEND_SERVICE_TOKEN="live-check-not-a-secret"
export JWT_SECRET="live-check-not-a-secret-32-characters" JWT_ALGORITHM=HS256 JWT_EXPIRE_MINUTES=60
export CORS_ORIGINS="" PORT=8000 DATABASE_SSL_MODE=prefer
export DATABASE_URL="postgresql://postgres:scratch@127.0.0.1:${PG_PORT}/scratch"
export HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE=600   # Day-1 shared budget (docs: 1200/min/IP)
unset MIGRATION_DATABASE_URL DB_OWNER_ROLE DB_RUNTIME_ROLE NANSEN_API_KEY || true

need_helius() {
  # The URL itself is asked for (hidden, via getpass) and validated by live_check.py before
  # any RPC request. A HELIUS_RPC_URL already in the environment is validated too and is
  # ignored (re-asked) if malformed. Nothing is echoed or written to disk.
  export HELIUS_PLAN_MONTHLY_CREDITS=1000000   # only true if your Helius plan is Free
}

case "${1:-}" in
  setup)
    git fetch -q origin claude/project-thread-89gswp
    git checkout -q claude/project-thread-89gswp
    git pull -q --ff-only origin claude/project-thread-89gswp
    python3 -m venv "$VENV"
    "$VENV/bin/pip" install -q --upgrade pip
    "$VENV/bin/pip" install -q -r requirements-dev.lock.txt
    "$PY" -m pytest -q -p no:warnings discovery/tests
    docker rm -f "$PG_NAME" >/dev/null 2>&1 || true
    docker run -d --name "$PG_NAME" -e POSTGRES_PASSWORD=scratch -e POSTGRES_DB=scratch \
      -p 127.0.0.1:${PG_PORT}:5432 postgres:16 >/dev/null
    for _ in $(seq 1 30); do docker exec "$PG_NAME" pg_isready -U postgres -d scratch >/dev/null 2>&1 && break; sleep 1; done
    sleep 2
    # Creates the Day-1 tables (incl. the shared rate-limit ledger) in the THROWAWAY container only.
    "$PY" -m alembic upgrade head >/dev/null
    TEST_DATABASE_URL="$DATABASE_URL" "$PY" -m pytest -q -p no:warnings discovery/tests/test_shared_limiter_integration.py
    "$PY" "$CHECK" preflight
    ;;
  hl)
    [[ $# -ge 2 ]] || { echo "usage: $0 hl <HL_WALLET_0x...>"; exit 2; }
    "$PY" "$CHECK" preflight >/dev/null
    "$PY" "$CHECK" hl-stream --coin BTC --coin ETH --seconds 60
    "$PY" "$CHECK" hl-fills --wallet "$2" --hours 24
    ;;
  sol)
    [[ $# -ge 2 ]] || { echo "usage: $0 sol <SOL_WALLET> [...]"; exit 2; }
    need_helius
    "$PY" "$CHECK" preflight >/dev/null
    shift
    args=(); for w in "$@"; do args+=(--wallet "$w"); done
    "$PY" "$CHECK" solana "${args[@]}"
    ;;
  check-helius)
    "$PY" "$CHECK" check-helius-url
    ;;
  summary)
    "$PY" "$CHECK" summary
    echo "Evidence file: $DISCOVERY_LIVE_DIR/evidence.jsonl (secrets redacted)"
    ;;
  cleanup)
    docker rm -f "$PG_NAME" >/dev/null 2>&1 || true
    rm -rf "$DISCOVERY_LIVE_DIR"
    echo "Scratch database and local research files removed."
    ;;
  *) sed -n 2,12p "$0"; exit 2 ;;
esac
