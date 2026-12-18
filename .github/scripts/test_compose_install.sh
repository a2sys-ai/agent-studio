#!/bin/sh
# Installs Agent Studio with deploy/compose on this machine's Docker engine and checks
# the result: one `up -d` brings the server up healthy on the latest schema, the generated
# keys survive `down` and `up`, an external DATABASE_URL replaces the bundled Postgres, and
# without STUDIO_RUNS the server cannot submit Runs. Removes its containers and volumes when it ends.
# Needs a Docker engine with Compose, and curl. Run: sh .github/scripts/test_compose_install.sh
set -eu
file=$(cd "$(dirname "$0")/../../deploy/compose" && pwd)/compose.yaml
project=studio-compose-test
external_project=studio-compose-test-external
external_db=studio-compose-test-external-db
external_db_port=${EXTERNAL_DB_PORT:-55432}
# The newest migration under backend/src/studio/database/migrations/versions.
schema_head=0008
# __version__ in backend/src/studio/__init__.py.
app_version=0.1.0
# The public repository the server names in its default Report an issue address.
public_repo=$(sed -n 's/^PUBLIC_REPO_URL = "\(.*\)"$/\1/p' "$(dirname "$file")/../../backend/src/studio/core/config.py")
[ -n "$public_repo" ] || { echo "PUBLIC_REPO_URL not found in backend/src/studio/core/config.py" >&2; exit 1; }

# Only these settings, not a deploy/compose/.env someone keeps locally. Without the
# Google values the server starts with Google sign-in off.
unset DATABASE_URL SESSION_SECRET ENCRYPTION_KEY GOOGLE_CLIENT_ID GOOGLE_CLIENT_SECRET STUDIO_RUNS ISSUE_REPORT_URL
export GIT_SHA=compose-test

# dc <project> <port> <compose arguments>
dc() {
  p=$1
  port=$2
  shift 2
  STUDIO_PORT=$port docker compose -p "$p" -f "$file" --env-file /dev/null "$@"
}

failures=0
ok() { echo "ok   $1"; }
fail() {
  echo "FAIL $1"
  echo "  $2"
  failures=$((failures + 1))
}

cleanup() {
  status=$?
  unset DATABASE_URL
  if [ "$status" -ne 0 ] || [ "$failures" -ne 0 ]; then
    for p in "$project" "$external_project"; do
      dc "$p" 0 ps -a || true
      dc "$p" 0 logs --no-color || true
    done
  fi
  dc "$project" 0 down --volumes --remove-orphans >/dev/null 2>&1 || true
  dc "$external_project" 0 down --volumes --remove-orphans >/dev/null 2>&1 || true
  docker rm -f -v "$external_db" >/dev/null 2>&1 || true
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# health <project> <service>: the container's health status, empty when it has none.
health() {
  id=$(dc "$1" 0 ps -aq "$2")
  [ -n "$id" ] && docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$id"
}

# exit_code <project> <service>
exit_code() {
  id=$(dc "$1" 0 ps -aq "$2")
  if [ -n "$id" ]; then
    docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$id"
  else
    echo "no container"
  fi
}

# wait_healthy <project> <service>: up to 5 minutes.
wait_healthy() {
  i=0
  until [ "$(health "$1" "$2" || true)" = healthy ]; do
    i=$((i + 1))
    if [ "$i" -gt 100 ]; then
      echo "$2 in $1 did not become healthy: $(health "$1" "$2" || true)" >&2
      return 1
    fi
    sleep 3
  done
}

# key_hashes <project>: hashes of the two stored keys, then of the two keys the server
# process (PID 1, uvicorn after studio-env's exec) runs with: four lines.
key_hashes() {
  dc "$1" 0 exec -T server sh -c '
    sha256sum /keys/session_secret /keys/encryption_key | cut -d" " -f1
    tr "\0" "\n" </proc/1/environ | grep -E "^(SESSION_SECRET|ENCRYPTION_KEY)=" | sort |
      while IFS= read -r line; do printf "%s" "${line#*=}" | sha256sum | cut -d" " -f1; done
  '
}

# check_install <project> <port> <expected services>
check_install() {
  p=$1
  port=$2
  services=$(dc "$p" "$port" ps -a --format '{{.Service}}' | sort | tr '\n' ' ')
  if [ "$services" = "$3" ]; then
    ok "$p: containers are $3"
  else
    fail "$p: containers are $3" "got: $services"
  fi

  for service in keys migrate; do
    state=$(exit_code "$p" "$service")
    if [ "$state" = "exited 0" ]; then
      ok "$p: $service exited with code 0"
    else
      fail "$p: $service exited with code 0" "got: $state"
    fi
  done

  current=$(dc "$p" "$port" exec -T server alembic -c /app/backend/alembic.ini current 2>&1) || true
  if printf '%s\n' "$current" | grep -qx "$schema_head (head)"; then
    ok "$p: alembic current in the server container is $schema_head (head)"
  else
    fail "$p: alembic current in the server container is $schema_head (head)" "got: $current"
  fi

  healthz=$(curl -fsS "http://127.0.0.1:$port/healthz" 2>&1) || true
  if [ "$healthz" = "{\"status\":\"ok\",\"version\":\"$app_version\",\"env\":\"production\",\"commit\":\"compose-test\",\"issue_report_url\":\"$public_repo/issues/new?template=bug_report.yml&version=$app_version\"}" ]; then
    ok "$p: /healthz answers 200 from the host with the release and the GIT_SHA the image was built with"
  else
    fail "$p: /healthz answers 200 from the host with the release and the GIT_SHA the image was built with" "got: $healthz"
  fi
}

echo "--- bundled Postgres"
dc "$project" 18000 up -d
wait_healthy "$project" postgres
wait_healthy "$project" server
ok "$project: postgres and server are healthy after one up -d"
check_install "$project" 18000 "keys migrate postgres server "

configured=$(dc "$project" 0 exec -T server python -c \
  "from studio.services import bench; print(bench.is_configured())" 2>&1 | tail -n 1) || true
if [ "$configured" = False ]; then
  ok "$project: without STUDIO_RUNS, bench.is_configured() is False"
else
  fail "$project: without STUDIO_RUNS, bench.is_configured() is False" "got: $configured"
fi

before=$(key_hashes "$project")
# Four hashes in two equal pairs: the process has both keys, and they are the stored ones.
# File order is session, encryption; the process lines are sorted, so encryption first.
set -- $before
if [ "$#" -eq 4 ] && [ "$1" = "$4" ] && [ "$2" = "$3" ] && [ "$1" != "$2" ]; then
  ok "$project: the server runs with the stored keys"
else
  fail "$project: the server runs with the stored keys" "file and process hashes differ"
fi

dc "$project" 18000 down
dc "$project" 18000 up -d
wait_healthy "$project" server
after=$(key_hashes "$project")
if [ "$after" = "$before" ]; then
  ok "$project: both keys are the same after down and up"
else
  fail "$project: both keys are the same after down and up" "before: $before / after: $after"
fi
check_install "$project" 18000 "keys migrate postgres server "

echo "--- external Postgres"
docker run -d --name "$external_db" -e POSTGRES_PASSWORD=external \
  -p "$external_db_port:5432" postgres:17 >/dev/null
i=0
# Over TCP: the image's setup server listens on the socket only.
until docker exec "$external_db" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; do
  i=$((i + 1))
  [ "$i" -le 60 ] || { echo "the external Postgres did not start" >&2; exit 1; }
  sleep 2
done
# The containers reach the external database through the host's published port.
host=$(hostname -I | awk '{print $1}')
export DATABASE_URL="postgresql+asyncpg://postgres:external@$host:$external_db_port/postgres"
dc "$external_project" 18001 up -d
wait_healthy "$external_project" server
check_install "$external_project" 18001 "keys migrate server "
version=$(docker exec "$external_db" psql -U postgres -At -c 'select version_num from alembic_version')
if [ "$version" = "$schema_head" ]; then
  ok "$external_project: the external database is at $schema_head"
else
  fail "$external_project: the external database is at $schema_head" "got: $version"
fi

if [ "$failures" -ne 0 ]; then
  echo "$failures check(s) failed." >&2
  exit 1
fi
echo "All checks passed."
