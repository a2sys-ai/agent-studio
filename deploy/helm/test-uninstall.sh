#!/bin/sh
# Checks deploy/helm/uninstall.sh on a cluster: one run removes the release and keeps the
# database's claim and the keys' Secret, a reinstall under the same name finds the data and
# the same keys, --delete-data removes both, another release in the namespace stays, and an
# external database keeps its rows while the output says the encrypted values are unreadable.
# With Runs on, it deletes the release's running runner Jobs with their pods, task pods,
# NetworkPolicies and Secrets but not another release's, keeps the results claim until
# --delete-data, and never deletes a claim given as runs.storage.existingClaim.
# The bundled PostgreSQL pods must start, so the cluster needs a default StorageClass and must
# be able to pull postgres:17 and busybox:1.36; the server and runner images are not needed.
# Needs helm and kubectl with a current context. Deletes the namespace it creates.
# Run: sh deploy/helm/test-uninstall.sh [namespace]
set -eu

here=$(cd "$(dirname "$0")" && pwd)
chart=$here/agent-studio
ns=${1:-agent-studio-uninstall-test}
failures=0

ok() { echo "ok: $1"; }
fail() {
  echo "FAIL: $1" >&2
  [ -z "${2:-}" ] || printf '  %s\n' "$2" >&2
  failures=$((failures + 1))
}

kubectl create namespace "$ns" >/dev/null
trap 'kubectl delete namespace "$ns" --wait=false >/dev/null 2>&1 || true' EXIT
k() { kubectl --namespace "$ns" "$@"; }
uninstall() { sh "$here/uninstall.sh" --namespace "$ns" "$@"; }

# wait_db <release>: the bundled PostgreSQL pod is ready.
wait_db() {
  k rollout status "statefulset/$1-agent-studio-postgresql" --timeout 5m >/dev/null
}
# psql_in <release> <sql>: runs SQL in the release's bundled PostgreSQL.
psql_in() {
  k exec "$1-agent-studio-postgresql-0" -- psql -U studio -d studio -v ON_ERROR_STOP=1 -At -c "$2"
}
# The server image is absent, so the migrations never run; a users table stands in for theirs.
add_user() {
  psql_in "$1" "create table if not exists users (email text primary key); insert into users values ('$2')" >/dev/null
}
has_user() {
  [ "$(psql_in "$1" "select count(*) from users where email = '$2'")" = 1 ]
}
# Prints a hash of each key, never the key itself.
key_hashes() {
  for key in SESSION_SECRET ENCRYPTION_KEY; do
    k get secret "$1-agent-studio" -o "jsonpath={.data.$key}" | base64 -d | sha256sum | cut -c1-16
  done
}
# A failed query prints a word, so a check that expects a number fails.
count() {
  names=$(k get "$@" -o name) || { echo "kubectl-failed"; return 0; }
  printf '%s' "$names" | grep -c . || true
}
contains() { printf '%s\n' "$1" | grep -Fq -- "$2"; }
lines_with() { printf '%s\n' "$1" | grep -Fc -- "$2" || true; }

release=studio
other=other
external=ext
secret=$release-agent-studio
pvc=data-$release-agent-studio-postgresql-0
selector=app.kubernetes.io/instance=$release

# Another release in the same namespace. Its database later serves as the external one.
helm install "$other" "$chart" --namespace "$ns" >/dev/null
helm install "$release" "$chart" --namespace "$ns" >/dev/null
wait_db "$other"
wait_db "$release"
add_user "$release" kept@example.com
before=$(key_hashes "$release")

echo "--- uninstall keeping the data"
out=$(uninstall "$release")
printf '%s\n' "$out"
if contains "$out" "External database" || contains "$out" "can no longer be decrypted"; then
  fail "the output of a bundled install mentions no external database" "$out"
else
  ok "the output of a bundled install mentions no external database"
fi
n=$(count deployments,statefulsets,services -l "$selector")
[ "$n" -eq 0 ] && ok "no Deployment, StatefulSet or Service of $release is left" ||
  fail "no Deployment, StatefulSet or Service of $release is left" "$n left"
if k get persistentvolumeclaim "$pvc" >/dev/null 2>&1 && contains "$out" "PersistentVolumeClaim $pvc"; then
  ok "the database's claim $pvc stays and the output names it"
else
  fail "the database's claim $pvc stays and the output names it"
fi
if k get secret "$secret" >/dev/null 2>&1 && contains "$out" "Secret $secret"; then
  ok "the keys' Secret $secret stays and the output names it"
else
  fail "the keys' Secret $secret stays and the output names it"
fi
contains "$out" "--delete-data --namespace $ns $release" && ok "the output gives the command that deletes them" ||
  fail "the output gives the command that deletes them"
k get deployment "$other-agent-studio" >/dev/null 2>&1 && ok "release $other's Deployment stays" ||
  fail "release $other's Deployment stays"

echo "--- install again under the same name"
helm install "$release" "$chart" --namespace "$ns" >/dev/null
wait_db "$release"
has_user "$release" kept@example.com && ok "the row added before the uninstall is still there" ||
  fail "the row added before the uninstall is still there"
[ "$(key_hashes "$release")" = "$before" ] && ok "both keys are the same as before the uninstall" ||
  fail "both keys are the same as before the uninstall"

echo "--- uninstall with --delete-data"
out=$(uninstall --delete-data "$release")
printf '%s\n' "$out"
if contains "$out" "External database" || contains "$out" "can no longer be decrypted"; then
  fail "the output of a bundled install mentions no external database" "$out"
else
  ok "the output of a bundled install mentions no external database"
fi
n=$(count persistentvolumeclaims -l "$selector")
[ "$n" -eq 0 ] && ok "no claim of $release is left" || fail "no claim of $release is left" "$n left"
k get secret "$secret" >/dev/null 2>&1 && fail "the keys' Secret $secret is deleted" ||
  ok "the keys' Secret $secret is deleted"
n=$(count deployments,statefulsets,services -l "$selector")
[ "$n" -eq 0 ] && ok "nothing of $release runs" || fail "nothing of $release runs" "$n left"
if k get deployment "$other-agent-studio" >/dev/null 2>&1 && k get secret "$other-agent-studio" >/dev/null 2>&1 &&
  k get persistentvolumeclaim "data-$other-agent-studio-postgresql-0" >/dev/null 2>&1; then
  ok "release $other's Deployment, Secret and claim stay"
else
  fail "release $other's Deployment, Secret and claim stay"
fi
out=$(uninstall "$release")
contains "$out" "Nothing of release $release is left" && ok "a second run finds nothing left" ||
  fail "a second run finds nothing left" "$out"

echo "--- helm status fails for another reason than a missing release"
guard=guard
helm install "$guard" "$chart" --namespace "$ns" >/dev/null
wait_db "$guard"
guard_pvc=data-$guard-agent-studio-postgresql-0
# guard_kept <case>: the release, its keys' Secret and its claim are all still there. A claim
# asked to be deleted stays while the database pod uses it, so it must not be marked for deletion.
guard_kept() {
  marked=$(k get persistentvolumeclaim "$guard_pvc" -o 'jsonpath={.metadata.deletionTimestamp}' 2>/dev/null) ||
    marked=missing
  if helm status "$guard" --namespace "$ns" >/dev/null 2>&1 && k get secret "$guard-agent-studio" >/dev/null 2>&1 &&
    [ -z "$marked" ]; then
    ok "$1: release $guard, its keys' Secret and its claim stay"
  else
    fail "$1: release $guard, its keys' Secret and its claim stay"
  fi
}
# stops <case> <PATH>: --delete-data with that PATH must fail on the helm status check itself.
stops() {
  if err=$(PATH="$2" "$sh" "$here/uninstall.sh" --namespace "$ns" --delete-data "$guard" 2>&1 >/dev/null); then
    fail "$1: the script stops at the helm status check" "it exited 0"
  elif contains "$err" "helm status $guard failed, so nothing was deleted"; then
    ok "$1: the script stops at the helm status check"
  else
    fail "$1: the script stops at the helm status check" "$err"
  fi
  guard_kept "$1"
}
sh=$(command -v sh)
fake=$(mktemp -d)

mkdir "$fake/unreachable"
printf '#!/bin/sh\nif [ "$1" = status ]; then echo "Error: Kubernetes cluster unreachable" >&2; exit 1; fi\nexec %s "$@"\n' \
  "$(command -v helm)" >"$fake/unreachable/helm"
chmod +x "$fake/unreachable/helm"
stops "cluster unreachable" "$fake/unreachable:$PATH"

# Only the other commands the script runs, so helm is not found.
mkdir "$fake/no-helm"
for tool in kubectl base64 grep cut; do
  printf '#!/bin/sh\nexec %s "$@"\n' "$(readlink -f "$(command -v "$tool")")" >"$fake/no-helm/$tool"
  chmod +x "$fake/no-helm/$tool"
done
stops "helm not on PATH" "$fake/no-helm"
rm -rf "$fake"

echo "--- release installed with another Helm storage driver"
# The default driver finds no release, but the release's workloads still run.
driver=driver
driver_pvc=data-$driver-agent-studio-postgresql-0
HELM_DRIVER=configmap helm install "$driver" "$chart" --namespace "$ns" >/dev/null
wait_db "$driver"
for flag in "" --delete-data; do
  label="another driver${flag:+, $flag}"
  if err=$(env -u HELM_DRIVER sh "$here/uninstall.sh" --namespace "$ns" $flag "$driver" 2>&1 >/dev/null); then
    fail "$label: the script stops because the release's workloads run" "it exited 0"
  elif contains "$err" "Helm finds no release $driver, but its workloads still run"; then
    ok "$label: the script stops because the release's workloads run"
  else
    fail "$label: the script stops because the release's workloads run" "$err"
  fi
done
marked=$(k get persistentvolumeclaim "$driver_pvc" -o 'jsonpath={.metadata.deletionTimestamp}' 2>/dev/null) ||
  marked=missing
if k get secret "$driver-agent-studio" >/dev/null 2>&1 && [ -z "$marked" ]; then
  ok "another driver: the keys' Secret and the claim of $driver stay"
else
  fail "another driver: the keys' Secret and the claim of $driver stay"
fi

echo "--- external database"
password=$(k get secret "$other-agent-studio" -o 'jsonpath={.data.POSTGRES_PASSWORD}' | base64 -d)
location=$other-agent-studio-postgresql:5432/studio
helm install "$external" "$chart" --namespace "$ns" \
  --set "externalDatabase.url=postgresql+asyncpg://studio:$password@$location" >/dev/null
add_user "$other" external@example.com
out=$(uninstall "$external")
printf '%s\n' "$out"
if [ "$(lines_with "$out" "External database $location")" -eq 1 ] && [ "$(lines_with "$out" "can no longer be decrypted")" -eq 0 ] &&
  k get secret "$external-agent-studio" >/dev/null 2>&1; then
  ok "keeping the data lists the external database and keeps the keys without a warning"
else
  fail "keeping the data lists the external database and keeps the keys without a warning"
fi
# The release is gone now: the script finds the external database from the kept Secret.
out=$(uninstall --delete-data "$external")
printf '%s\n' "$out"
has_user "$other" external@example.com && ok "the external database keeps its row" ||
  fail "the external database keeps its row"
[ "$(lines_with "$out" "$location")" -eq 1 ] && ok "the output names the external database once" ||
  fail "the output names the external database once" "$(lines_with "$out" "$location") lines"
[ "$(lines_with "$out" "can no longer be decrypted")" -eq 1 ] &&
  ok "one line says the encrypted values can no longer be read" ||
  fail "one line says the encrypted values can no longer be read"
contains "$out" "$password" && fail "the output does not show the database password" ||
  ok "the output does not show the database password"
k get secret "$external-agent-studio" >/dev/null 2>&1 && fail "the keys' Secret of $external is deleted" ||
  ok "the keys' Secret of $external is deleted"

echo "--- Runs"
# A stand-in runner: any image works, since the script tells the release's Jobs by their
# ServiceAccount and the server labels them only with the Run's id.
runs=runs
runs_other="runs-other"
byo=byo
byo_claim="byo-results"
runs_claim=$runs-agent-studio-runs
install_runs() {
  name=$1
  shift
  helm install "$name" "$chart" --namespace "$ns" --set runs.runnerImage=busybox:1.36 "$@" >/dev/null
}
# start_run <release> <run id>: a runner Job that runs as the release's runner ServiceAccount
# with its Run's Secret, as the server starts it, once its pod is ready.
start_run() {
  k apply -f - >/dev/null <<EOF
apiVersion: v1
kind: Secret
metadata:
  name: $2
  labels:
    run-id: $2
stringData:
  MODEL_API_KEY: test
---
apiVersion: batch/v1
kind: Job
metadata:
  name: $2
  labels:
    run-id: $2
spec:
  backoffLimit: 0
  template:
    metadata:
      labels:
        run-id: $2
    spec:
      serviceAccountName: $1-agent-studio-runner
      restartPolicy: Never
      terminationGracePeriodSeconds: 5
      containers:
        - name: job
          image: busybox:1.36
          command: ["sleep", "3600"]
          envFrom:
            - secretRef:
                name: $2
EOF
  i=0
  until [ "$(count pods -l "job-name=$2")" = 1 ]; do
    i=$((i + 1))
    [ "$i" -le 60 ] || { echo "Job $2 started no pod" >&2; return 1; }
    sleep 2
  done
  k wait --for=condition=Ready pod -l "job-name=$2" --timeout 3m >/dev/null
}
# start_task <run id>: a task pod owned by the Run's runner pod and a NetworkPolicy owned by
# the task pod, as the runner creates them.
start_task() {
  runner=$(k get pods -l "job-name=$1" -o 'jsonpath={.items[0].metadata.name}')
  runner_uid=$(k get pod "$runner" -o 'jsonpath={.metadata.uid}')
  k apply -f - >/dev/null <<EOF
apiVersion: v1
kind: Pod
metadata:
  name: $1-task
  labels:
    app: sandbox
    studio_run: $1
  ownerReferences:
    - apiVersion: v1
      kind: Pod
      name: $runner
      uid: $runner_uid
      blockOwnerDeletion: false
spec:
  terminationGracePeriodSeconds: 5
  containers:
    - name: main
      image: busybox:1.36
      command: ["sleep", "3600"]
EOF
  task_uid=$(k get pod "$1-task" -o 'jsonpath={.metadata.uid}')
  k apply -f - >/dev/null <<EOF
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: $1-task-egress
  ownerReferences:
    - apiVersion: v1
      kind: Pod
      name: $1-task
      uid: $task_uid
      blockOwnerDeletion: false
spec:
  podSelector:
    matchLabels:
      studio_run: $1
  policyTypes: [Egress]
EOF
  k wait --for=condition=Ready "pod/$1-task" --timeout 3m >/dev/null
}
# gone_within <seconds> <kubectl get arguments>: nothing matches before the time is up.
gone_within() {
  limit=$1
  shift
  i=0
  while [ "$(count "$@")" != 0 ]; do
    i=$((i + 5))
    [ "$i" -le "$limit" ] || return 1
    sleep 5
  done
}

install_runs "$runs"
install_runs "$runs_other"
start_run "$runs" run-a
start_task run-a
start_run "$runs_other" run-b

# A release without Runs, and an installed one with Runs but no Job, next to another release's
# running Job: nothing about Jobs is printed.
quiet="no-runs"
idle="runs-idle"
helm install "$quiet" "$chart" --namespace "$ns" >/dev/null
install_runs "$idle"
for name in "$quiet" "$idle"; do
  for pass in first second; do
    err=$(uninstall --delete-data "$name" 2>&1 >/dev/null)
    [ -z "$err" ] && ok "$pass uninstall of $name prints nothing on stderr" ||
      fail "$pass uninstall of $name prints nothing on stderr" "$err"
  done
done

out=$(uninstall "$runs")
printf '%s\n' "$out"
n=$(count jobs run-a --ignore-not-found)
[ "$n" -eq 0 ] && ok "the runner Job of $runs is deleted" || fail "the runner Job of $runs is deleted" "$n left"
n=$(count pods -l job-name=run-a)
[ "$n" -eq 0 ] && ok "the runner Job's pod is gone when the script ends" ||
  fail "the runner Job's pod is gone when the script ends" "$n left"
n=$(count pods -l studio_run=run-a)
[ "$n" -eq 0 ] && ok "the Run's task pod is gone when the script ends" ||
  fail "the Run's task pod is gone when the script ends" "$n left"
gone_within 120 networkpolicies run-a-task-egress --ignore-not-found &&
  ok "the task pod's NetworkPolicy is gone within 2 minutes" ||
  fail "the task pod's NetworkPolicy is gone within 2 minutes"
n=$(count secrets -l run-id=run-a)
[ "$n" -eq 0 ] && ok "the Run's Secret is deleted" || fail "the Run's Secret is deleted" "$n left"
contains "$out" "Deleted runner Job run-a" && ok "the output names the deleted Job" ||
  fail "the output names the deleted Job"
if k get persistentvolumeclaim "$runs_claim" >/dev/null 2>&1 && contains "$out" "PersistentVolumeClaim $runs_claim"; then
  ok "the results claim $runs_claim stays and the output names it"
else
  fail "the results claim $runs_claim stays and the output names it"
fi
n=$(count jobs run-b --ignore-not-found)
[ "$n" -eq 1 ] && ok "release $runs_other's runner Job stays" || fail "release $runs_other's runner Job stays" "$n left"
k wait --for=condition=Ready pod -l job-name=run-b --timeout 10s >/dev/null 2>&1 &&
  ok "release $runs_other's runner pod keeps running" || fail "release $runs_other's runner pod keeps running"
n=$(count secrets -l run-id=run-b)
[ "$n" -eq 1 ] && ok "release $runs_other's Run Secret stays" || fail "release $runs_other's Run Secret stays" "$n left"

out=$(uninstall --delete-data "$runs")
printf '%s\n' "$out"
n=$(count persistentvolumeclaims -l "app.kubernetes.io/instance=$runs,app.kubernetes.io/component=runs")
[ "$n" -eq 0 ] && ok "--delete-data deletes the results claim of $runs" ||
  fail "--delete-data deletes the results claim of $runs" "$n left"
contains "$out" "Nothing of release $runs is left" && ok "nothing of $runs is left after --delete-data" ||
  fail "nothing of $runs is left after --delete-data" "$out"
n=$(count jobs run-b --ignore-not-found)
[ "$n" -eq 1 ] && ok "release $runs_other's runner Job still stays" ||
  fail "release $runs_other's runner Job still stays" "$n left"

echo "--- Runs of a release removed with helm uninstall alone"
# The server Deployment is gone, so the script finds the Job by the runner ServiceAccount's
# default name.
gone="runs-gone"
install_runs "$gone"
start_run "$gone" run-c
helm uninstall "$gone" --namespace "$ns" --wait >/dev/null
err_file=$(mktemp)
out=$(uninstall "$gone" 2>"$err_file")
printf '%s\n' "$out"
[ ! -s "$err_file" ] && ok "finding the Job of $gone prints nothing on stderr" ||
  fail "finding the Job of $gone prints nothing on stderr" "$(cat "$err_file")"
rm -f "$err_file"
n=$(count jobs run-c --ignore-not-found)
[ "$n" -eq 0 ] && ok "the runner Job of $gone is deleted after helm uninstall" ||
  fail "the runner Job of $gone is deleted after helm uninstall" "$n left"
n=$(count pods -l job-name=run-c)
[ "$n" -eq 0 ] && ok "the runner pod of $gone is gone when the script ends" ||
  fail "the runner pod of $gone is gone when the script ends" "$n left"
n=$(count jobs run-b --ignore-not-found)
[ "$n" -eq 1 ] && ok "release $runs_other's runner Job stays after $gone's uninstall" ||
  fail "release $runs_other's runner Job stays after $gone's uninstall" "$n left"

# A release that is not installed, whose default runner ServiceAccount name belongs to
# another installed release: that release's Job stays.
taken="runs-other-agent-studio"
out=$(uninstall "$taken")
printf '%s\n' "$out"
n=$(count jobs run-b --ignore-not-found)
[ "$n" -eq 1 ] && ok "a release named like another's runner ServiceAccount leaves that release's Job" ||
  fail "a release named like another's runner ServiceAccount leaves that release's Job" "$n left"

# With fullnameOverride the default name does not match, so the Job stays and stderr says why.
override="runs-override"
install_runs "$override" --set fullnameOverride=custom-agent-studio
start_run custom run-e
helm uninstall "$override" --namespace "$ns" --wait >/dev/null
err=$(uninstall "$override" 2>&1 >/dev/null)
printf '%s\n' "$err"
if contains "$err" "installed with nameOverride or fullnameOverride" && contains "$err" "custom-agent-studio-runner"; then
  ok "a release gone with fullnameOverride is told its runner Jobs were not found"
else
  fail "a release gone with fullnameOverride is told its runner Jobs were not found" "$err"
fi
k delete job run-e --wait=false >/dev/null

echo "--- Runs on a claim given as runs.storage.existingClaim"
k apply -f - >/dev/null <<EOF
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: $byo_claim
spec:
  accessModes: [ReadWriteOnce]
  resources:
    requests:
      storage: 1Gi
EOF
install_runs "$byo" --set "runs.storage.existingClaim=$byo_claim"
out=$(uninstall --delete-data "$byo")
printf '%s\n' "$out"
if k get persistentvolumeclaim "$byo_claim" >/dev/null 2>&1 && contains "$out" "PersistentVolumeClaim $byo_claim"; then
  ok "--delete-data keeps the claim $byo_claim and the output names it"
else
  fail "--delete-data keeps the claim $byo_claim and the output names it"
fi
n=$(count persistentvolumeclaims -l "app.kubernetes.io/instance=$byo")
[ "$n" -eq 0 ] && ok "no claim of $byo's own is left" || fail "no claim of $byo's own is left" "$n left"

if [ "$failures" -gt 0 ]; then
  echo "$failures check(s) failed" >&2
  exit 1
fi
echo "All uninstall checks passed."
