#!/bin/sh
# Checks deploy/compose/uninstall.sh on this machine's Docker engine: one run removes the
# project's containers and keeps its postgres-data and keys volumes, the next `up` finds the
# data, --delete-data removes the volumes, another Compose project keeps running, and an
# external database keeps its rows while the output says the encrypted values are unreadable.
# With STUDIO_RUNS=k3s, it removes the k3s container the Runs run in and names each volume of
# the Runs' results and the k3s cluster and the runner image it leaves.
# Removes its containers and volumes when it ends.
# Needs a Docker engine with Compose. Run: sh .github/scripts/test_compose_uninstall.sh
set -eu
dir=$(cd "$(dirname "$0")/../../deploy/compose" && pwd)
file=$dir/compose.yaml
project=studio-uninstall-test
other=studio-uninstall-test-other
external_project=studio-uninstall-test-external
runs_project=studio-uninstall-test-runs
external_db=studio-uninstall-test-external-db
external_db_port=${EXTERNAL_DB_PORT:-55433}

# Only these settings, not a deploy/compose/.env someone keeps locally.
unset DATABASE_URL SESSION_SECRET ENCRYPTION_KEY GOOGLE_CLIENT_ID GOOGLE_CLIENT_SECRET STUDIO_RUNS
export GIT_SHA=compose-test

# dc <project> <port> <compose arguments>
dc() {
  p=$1
  port=$2
  shift 2
  STUDIO_PORT=$port docker compose -p "$p" -f "$file" --env-file /dev/null "$@"
}
uninstall() { sh "$dir/uninstall.sh" --env-file /dev/null "$@"; }

failures=0
ok() { echo "ok   $1"; }
fail() {
  echo "FAIL $1"
  [ -z "${2:-}" ] || echo "  $2"
  failures=$((failures + 1))
}

cleanup() {
  status=$?
  unset DATABASE_URL STUDIO_RUNS
  if [ "$status" -ne 0 ] || [ "$failures" -ne 0 ]; then
    for p in "$project" "$external_project"; do
      dc "$p" 0 ps -a || true
      dc "$p" 0 logs --no-color || true
    done
  fi
  for p in "$project" "$other" "$external_project"; do
    dc "$p" 0 down --volumes --remove-orphans >/dev/null 2>&1 || true
  done
  (
    export STUDIO_RUNS=k3s
    if [ "$status" -ne 0 ] || [ "$failures" -ne 0 ]; then
      dc "$runs_project" 0 ps -a || true
      dc "$runs_project" 0 logs --no-color || true
    fi
    dc "$runs_project" 0 down --volumes --remove-orphans >/dev/null 2>&1 || true
  )
  docker rm -f -v "$external_db" >/dev/null 2>&1 || true
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# wait_healthy <project> <service>: up to 5 minutes.
wait_healthy() {
  i=0
  until [ "$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' \
    "$(dc "$1" 0 ps -aq "$2")" 2>/dev/null || true)" = healthy ]; do
    i=$((i + 1))
    if [ "$i" -gt 100 ]; then
      echo "$2 in $1 did not become healthy" >&2
      return 1
    fi
    sleep 3
  done
}

# psql_in <project> <sql>: runs SQL in the project's bundled Postgres.
psql_in() {
  dc "$1" 0 exec -T postgres psql -U studio -d studio -v ON_ERROR_STOP=1 -At -c "$2"
}
user_sql() {
  echo "insert into users (email, name, role, created_at) values ('$1', 'Kept', 'member', now())"
}
count_sql() {
  echo "select count(*) from users where email = '$1'"
}
key_hashes() {
  dc "$1" 0 exec -T server sha256sum /keys/session_secret /keys/encryption_key | cut -d" " -f1
}
project_containers() { docker ps -aq --filter "label=com.docker.compose.project=$1" | grep -c . || true; }
running_containers() { docker ps -q --filter "label=com.docker.compose.project=$1" | grep -c . || true; }
project_volumes() { docker volume ls -q --filter "label=com.docker.compose.project=$1" | grep -c . || true; }
contains() { printf '%s\n' "$1" | grep -Fq -- "$2"; }
lines_with() { printf '%s\n' "$1" | grep -Fc -- "$2" || true; }

echo "--- another project"
dc "$other" 0 up -d postgres
wait_healthy "$other" postgres

echo "--- bundled Postgres"
dc "$project" 18010 up -d
wait_healthy "$project" server
psql_in "$project" "$(user_sql kept@example.com)" >/dev/null
before=$(key_hashes "$project")

out=$(uninstall --project-name "$project")
printf '%s\n' "$out"
if contains "$out" "External database" || contains "$out" "can no longer be decrypted"; then
  fail "the output of a bundled install mentions no external database" "$out"
else
  ok "the output of a bundled install mentions no external database"
fi
n=$(dc "$project" 0 ps -aq | grep -c . || true)
[ "$n" -eq 0 ] && ok "docker compose ps -a shows no container of $project" ||
  fail "docker compose ps -a shows no container of $project" "$n left"
for volume in "${project}_postgres-data" "${project}_keys"; do
  if docker volume inspect "$volume" >/dev/null 2>&1 && contains "$out" "Volume $volume"; then
    ok "volume $volume stays and the output names it"
  else
    fail "volume $volume stays and the output names it"
  fi
done
contains "$out" "--delete-data --project-name $project" && ok "the output gives the command that deletes them" ||
  fail "the output gives the command that deletes them"
[ "$(running_containers "$other")" -eq 1 ] && ok "$other's container keeps running" ||
  fail "$other's container keeps running"

dc "$project" 18010 up -d
wait_healthy "$project" server
[ "$(psql_in "$project" "$(count_sql kept@example.com)")" = 1 ] &&
  ok "the row added before the uninstall is there after the next up" ||
  fail "the row added before the uninstall is there after the next up"
[ "$(key_hashes "$project")" = "$before" ] && ok "both keys are the same after the next up" ||
  fail "both keys are the same after the next up"

out=$(uninstall --delete-data --project-name "$project")
printf '%s\n' "$out"
if contains "$out" "External database" || contains "$out" "can no longer be decrypted"; then
  fail "the output of a bundled install mentions no external database" "$out"
else
  ok "the output of a bundled install mentions no external database"
fi
n=$(project_volumes "$project")
[ "$n" -eq 0 ] && ok "docker volume ls shows no volume of $project" ||
  fail "docker volume ls shows no volume of $project" "$n left"
[ "$(project_containers "$project")" -eq 0 ] && ok "no container of $project is left" ||
  fail "no container of $project is left"
if [ "$(running_containers "$other")" -eq 1 ] && [ "$(project_volumes "$other")" -ge 1 ]; then
  ok "$other's container keeps running and its volumes stay"
else
  fail "$other's container keeps running and its volumes stay"
fi

echo "--- external Postgres"
docker run -d --name "$external_db" -e POSTGRES_PASSWORD=external \
  -p "$external_db_port:5432" postgres:17 >/dev/null
i=0
until docker exec "$external_db" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; do
  i=$((i + 1))
  [ "$i" -le 60 ] || { echo "the external Postgres did not start" >&2; exit 1; }
  sleep 2
done
host=$(hostname -I | awk '{print $1}')
location=$host:$external_db_port/postgres
# A bundled postgres left running from before DATABASE_URL was set: the install still uses
# the external database.
dc "$external_project" 18011 up -d postgres
wait_healthy "$external_project" postgres
export DATABASE_URL="postgresql+asyncpg://postgres:external@$location"
dc "$external_project" 18011 up -d
wait_healthy "$external_project" server
docker exec "$external_db" psql -U postgres -v ON_ERROR_STOP=1 -c "$(user_sql external@example.com)" >/dev/null

# With another DATABASE_URL in the environment, as after .env changed: the script reads the
# install's own from its containers. The changed value also keeps the postgres profile off,
# so `down` skips the old bundled postgres and the script must remove it itself.
out=$(env DATABASE_URL=postgresql+asyncpg://u:p@changed.example.com:5432/other \
  sh "$dir/uninstall.sh" --env-file /dev/null --project-name "$external_project")
printf '%s\n' "$out"
if [ "$(lines_with "$out" "External database $location")" -eq 1 ] && ! contains "$out" changed.example.com; then
  ok "the install's own DATABASE_URL names the external database"
else
  fail "the install's own DATABASE_URL names the external database"
fi
n=$(project_containers "$external_project")
[ "$n" -eq 0 ] && ok "no container of $external_project is left, the old bundled postgres included" ||
  fail "no container of $external_project is left, the old bundled postgres included" "$n left"
[ "$(lines_with "$out" "can no longer be decrypted")" -eq 0 ] && ok "keeping the keys does not warn about them" ||
  fail "keeping the keys does not warn about them"

out=$(uninstall --delete-data --project-name "$external_project")
printf '%s\n' "$out"
[ "$(docker exec "$external_db" psql -U postgres -At -c "$(count_sql external@example.com)")" = 1 ] &&
  ok "the external database keeps its row" || fail "the external database keeps its row"
[ "$(lines_with "$out" "$location")" -eq 1 ] && ok "the output names the external database once" ||
  fail "the output names the external database once" "$(lines_with "$out" "$location") lines"
[ "$(lines_with "$out" "can no longer be decrypted")" -eq 1 ] &&
  ok "one line says the encrypted values can no longer be read" ||
  fail "one line says the encrypted values can no longer be read"
contains "$out" "external@" && fail "the output does not show the database password" ||
  ok "the output does not show the database password"
n=$(project_volumes "$external_project")
[ "$n" -eq 0 ] && ok "no volume of $external_project is left" || fail "no volume of $external_project is left" "$n left"

echo "--- Runs on (STUDIO_RUNS=k3s)"
# A bundled database, and the install and its uninstall both see STUDIO_RUNS=k3s, as from the
# same .env.
unset DATABASE_URL
export STUDIO_RUNS=k3s
dc "$runs_project" 18012 up -d
wait_healthy "$runs_project" server
out=$(uninstall --project-name "$runs_project")
printf '%s\n' "$out"
n=$(project_containers "$runs_project")
[ "$n" -eq 0 ] && ok "docker ps -a shows no container of $runs_project, k3s included" ||
  fail "docker ps -a shows no container of $runs_project, k3s included" "$n left"
for volume in runs k3s-data k3s-kubelet kubeconfig task-images; do
  name=${runs_project}_$volume
  # One line with the volume's name and what it holds.
  if docker volume inspect "$name" >/dev/null 2>&1 &&
    [ "$(printf '%s\n' "$out" | grep -Ec "^  Volume $name: [A-Za-z]")" -eq 1 ]; then
    ok "volume $name stays and one line of the output says what it holds"
  else
    fail "volume $name stays and one line of the output says what it holds"
  fi
done
contains "$out" "Image agent-studio-runner:local" && ok "the output names the runner image agent-studio-runner:local" ||
  fail "the output names the runner image agent-studio-runner:local"
docker image inspect agent-studio-runner:local >/dev/null 2>&1 && ok "the runner image stays" ||
  fail "the runner image stays"

out=$(uninstall --delete-data --project-name "$runs_project")
printf '%s\n' "$out"
n=$(project_volumes "$runs_project")
[ "$n" -eq 0 ] && ok "docker volume ls shows no volume of $runs_project after --delete-data" ||
  fail "docker volume ls shows no volume of $runs_project after --delete-data" "$n left"
contains "$out" "External database" && fail "the output of a bundled install with Runs on mentions no external database" ||
  ok "the output of a bundled install with Runs on mentions no external database"
unset STUDIO_RUNS

if [ "$failures" -ne 0 ]; then
  echo "$failures check(s) failed." >&2
  exit 1
fi
echo "All checks passed."
