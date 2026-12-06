#!/usr/bin/env bash
# Disposable PostgreSQL, fixture data only. Run from the repository root.
set -euo pipefail

project="astrofi-ci-$(date -u +%Y%m%d%H%M%S)-$$"
env_file=$(mktemp)
compose=(docker compose --env-file "$env_file" -p "$project" -f infra/compose/docker-compose.core.yml)
backend_image="$project-backend"
stale_image="$project-stale-init"
stale_log=$(mktemp)
export ASTROFI_WEB_PORT="${ASTROFI_QA_WEB_PORT:-15183}"
export ASTROFI_API_PORT="${ASTROFI_QA_API_PORT:-18010}"
export ASTROFI_POSTGRES_PASSWORD='fixture-only'
export ASTROFI_DATABASE_URL='postgresql+psycopg://finagent:fixture-only@postgres:5432/finagent'
export ASTROFI_APP_ENV=development ASTROFI_NEWS_MODE=fixture ASTROFI_SEED_MARKET=true
export ASTROFI_API_ENV_FILE=./.env.ci-omitted
export ASTROFI_MARKET_SNAPSHOT_ID=market-fixture-2026-09-09-v1
# Compare immutable local image IDs without per-build provenance descriptors.
export BUILDX_NO_DEFAULT_ATTESTATIONS=1

cleanup() {
    code=$?
    if [[ $code -ne 0 ]]; then
        "${compose[@]}" ps -a || true
        "${compose[@]}" logs --tail 60 || true
    fi
    "${compose[@]}" down --volumes || true
    docker image rm "$stale_image" "$backend_image" "$project-frontend" >/dev/null 2>&1 || true
    rm -f "$env_file" "$stale_log"
}
trap cleanup EXIT

database_state() {
    "${compose[@]}" exec -T postgres psql -X -qAt -v ON_ERROR_STOP=1 -U finagent -d finagent -c "
        SELECT version_num FROM alembic_version;
        SELECT content_hash FROM dataset_snapshots
         WHERE id='market-fixture-2026-09-09-v1' AND status='published';
        SELECT count(*) FROM instruments;
        SELECT count(*) FROM price_bars;
        SELECT count(*) FROM market_features;"
}

check_startup() {
    local api init api_image init_image
    api=$("${compose[@]}" ps -q api)
    init=$("${compose[@]}" ps -aq market-init)
    test "$(docker inspect --format '{{.State.Status}}' "$init")" = exited
    test "$(docker inspect --format '{{.State.ExitCode}}' "$init")" = 0
    api_image=$(docker inspect --format '{{.Image}}' "$api")
    init_image=$(docker inspect --format '{{.Image}}' "$init")
    if [[ $api_image != "$candidate" || $init_image != "$candidate" ]]; then
        printf 'Image mismatch: expected=%s api=%s market-init=%s\n' "$candidate" "$api_image" "$init_image" >&2
        return 1
    fi
    curl --fail --silent --show-error --max-time 10 "http://127.0.0.1:$ASTROFI_WEB_PORT/api/v1/ready" |
        python -c 'import json, sys; r=json.load(sys.stdin); assert r["status"]=="ready"; assert r["dataset_snapshot_id"]=="market-fixture-2026-09-09-v1"'
}

"${compose[@]}" config --format json | python -c '
import json, sys
services = json.load(sys.stdin)["services"]
api, init = services["api"], services["market-init"]
assert api["image"] == init["image"] and api.get("build") and not init.get("build")
'
"${compose[@]}" build api frontend
candidate=$(docker image inspect --format '{{.Id}}' "$backend_image")
SECONDS=0
"${compose[@]}" up -d --no-build --wait --wait-timeout 300
check_startup
echo "Cold boot to ready: $SECONDS seconds"

baseline=$(database_state)
mapfile -t snapshot <<< "$baseline"
[[ ${#snapshot[@]} -eq 5 && ${snapshot[1]} =~ ^[0-9a-f]{64}$ ]]
[[ ${snapshot[2]} -eq 50 && ${snapshot[3]} -gt 0 && ${snapshot[3]} -eq ${snapshot[4]} ]]
head_revision=$("${compose[@]}" exec -T api alembic heads | awk '{ print $1 }')
test "$head_revision" = "${snapshot[0]}"
postgres=$("${compose[@]}" ps -q postgres)
echo "Cold DB state (revision, snapshot SHA-256, symbols, bars, features):"
printf '%s\n' "$baseline"

# Build a stale initializer missing exactly the current migration, as on an old checkout.
printf 'FROM %s\nRUN set -- alembic/versions/%s*.py; test "$#" -eq 1 && test -f "$1" && rm "$1"\n' \
    "$backend_image" "$head_revision" | docker build -t "$stale_image" -
docker tag "$stale_image" "$backend_image"
if "${compose[@]}" up --no-deps --no-build --force-recreate --exit-code-from market-init market-init >"$stale_log" 2>&1; then
    echo "The stale initializer unexpectedly succeeded" >&2
    exit 1
fi
cat "$stale_log"
grep -F "Can't locate revision identified by '$head_revision'" "$stale_log"
stale_init=$("${compose[@]}" ps -aq market-init)

# Rebuild from the candidate checkout while the shared tag still points to the stale image.
stale_id=$(docker image inspect --format '{{.Id}}' "$stale_image")
"${compose[@]}" up -d --build --wait --wait-timeout 120
candidate=$(docker image inspect --format '{{.Id}}' "$backend_image")
test "$candidate" != "$stale_id"
check_startup
test "$stale_init" != "$("${compose[@]}" ps -aq market-init)"
test "$postgres" = "$("${compose[@]}" ps -q postgres)"
test "$baseline" = "$(database_state)"
echo "Stale initializer replaced and PostgreSQL content preserved"

# Recreate containers against the retained volume, exercising the published seed skip.
"${compose[@]}" down
"${compose[@]}" up -d --no-build --wait --wait-timeout 120
check_startup
test "$baseline" = "$(database_state)"
"${compose[@]}" logs --no-color market-init | grep -F 'already_published'
echo "Retained-volume startup preserved the same migration and market snapshot"
