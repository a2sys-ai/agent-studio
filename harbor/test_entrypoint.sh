#!/usr/bin/env bash
# Offline tests for how entrypoint.sh uploads outputs and gets cluster credentials.
# gcloud and timeout are stand-ins that record argv. Run: bash harbor/test_entrypoint.sh
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENTRYPOINT="$HERE/entrypoint.sh"
BASE_PATH="$PATH"

# Copied from `_build_job_request` in `services/bench.py`; changing it there does not fail this test.
GRACE_PERIOD_SEC=120
UPLOAD_BUDGET_SEC="$(sed -n 's/^UPLOAD_BUDGET_SEC=//p' "$ENTRYPOINT")"
UPLOAD_KILL_AFTER_SEC="$(sed -n 's/^UPLOAD_KILL_AFTER_SEC=//p' "$ENTRYPOINT")"

failures=()
fail() { failures+=("$1"); }

# $1 is the harbor stand-in's behavior (`ok` `fail` `wedged`); the rest override env.
run_case() {
  local mode="$1"
  shift

  WORK="$(mktemp -d)"
  export STUB_LOG="$WORK/calls.log"
  : >"$STUB_LOG"

  mkdir -p "$WORK/bin" "$WORK/jobs"
  # A regular file, so no directory can be made under it even as root.
  : >"$WORK/blocker"
  mkdir -p "$WORK/jobs/run-x/log-summary-date-ranges"
  echo '{"reward": 1.0}' >"$WORK/jobs/run-x/log-summary-date-ranges/result.json"
  echo 'harbor job log' >"$WORK/jobs/run-x/job.log"

  cat >"$WORK/bin/gcloud" <<'STUB'
#!/usr/bin/env bash
echo "gcloud $*" >>"$STUB_LOG"
case "$1" in
  # Widens the setup window so a signal can land in it.
  container) sleep "${STUB_GCLOUD_CRED_SLEEP:-0}"; exit "${STUB_GCLOUD_CRED_RC:-0}" ;;
  storage) exit "${STUB_GCLOUD_CP_RC:-0}" ;;
  *) exit 0 ;;
esac
STUB

  cat >"$WORK/bin/timeout" <<'STUB'
#!/usr/bin/env bash
opts=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    -k) opts="$opts -k $2"; shift 2 ;;
    -*) opts="$opts $1"; shift ;;
    *) break ;;
  esac
done
echo "timeout$opts $1" >>"$STUB_LOG"
shift
exec "$@"
STUB

  # wedged ignores SIGTERM, like a harbor that never returns.
  cat >"$WORK/bin/harbor-stub" <<'STUB'
#!/usr/bin/env bash
echo "harbor-stub ran" >>"$STUB_LOG"
echo "harbor-stub stdout line"
echo "harbor-stub stderr line" >&2
case "${STUB_HARBOR_MODE:-ok}" in
  wedged) trap '' TERM; while :; do sleep 0.2; done ;;
  fail) exit 3 ;;
  # Exits while a child it left still writes to its output.
  lingering) (sleep 0.5; echo "harbor-stub late line") & exit 0 ;;
  *) exit 0 ;;
esac
STUB
  chmod +x "$WORK/bin/gcloud" "$WORK/bin/timeout" "$WORK/bin/harbor-stub"

  # Stand-in for google-cloud-storage that copies each upload to $STUB_GCS_DIR/<bucket>/<name>.
  mkdir -p "$WORK/fake-gcs/google/cloud"
  : >"$WORK/fake-gcs/google/__init__.py"
  : >"$WORK/fake-gcs/google/cloud/__init__.py"
  cat >"$WORK/fake-gcs/google/cloud/storage.py" <<'STUB'
import os
import shutil


class _Blob:
    def __init__(self, bucket, name):
        self._bucket, self._name = bucket, name

    def upload_from_filename(self, filename, **kwargs):
        target = os.path.join(os.environ["STUB_GCS_DIR"], self._bucket, self._name)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copyfile(filename, target)
        with open(os.environ["STUB_LOG"], "a") as log:
            log.write(f"gcs-sdk {self._bucket} {self._name}\n")


class _Bucket:
    def __init__(self, name):
        self._name = name

    def blob(self, name):
        return _Blob(self._name, name)


class Client:
    def bucket(self, name):
        return _Bucket(name)
STUB
  export STUB_GCS_DIR="$WORK/gcs"
  export PYTHONPATH="$WORK/fake-gcs:$HERE"
  export HARBOR_UPLOAD_PYTHON="${TEST_PYTHON:-python3}"

  export PATH="$WORK/bin:$BASE_PATH"
  export STUB_HARBOR_MODE="$mode"
  export HARBOR_JOB_CONFIG="job: fake"
  export HARBOR_JOB_CONFIG_PATH="$WORK/job.yaml"
  export HARBOR_JOBS_DIR="$WORK/jobs"
  export HARBOR_GKE_CLUSTER=c HARBOR_GKE_REGION=r HARBOR_GKE_PROJECT=p
  export GCS_RESULT_PREFIX="gs://bucket/runs/run-x"
  unset STUB_GCLOUD_CP_RC STUB_GCLOUD_CRED_RC HARBOR_ENVIRONMENT GCS_SPAN_PREFIX
  # `NAME=value` sets a variable; `-NAME` removes it. `@WORK@` in a value stands for this
  # case's scratch directory.
  while [ "$#" -gt 0 ]; do
    case "$1" in
      -*) unset "${1#-}" ;;
      *) export "${1//@WORK@/$WORK}" ;;
    esac
    shift
  done

  local started ended
  started="$(date +%s)"
  bash "$ENTRYPOINT" "$WORK/bin/harbor-stub" >"$WORK/out.log" 2>&1 &
  local pid=$!

  # Waiting for the marker tells a signal not received apart from one not handled.
  local marker=""
  case "$mode" in
    wedged) marker='실행:' ;;
    setup) marker='kubeconfig 생성' ;;
  esac
  if [ -n "$marker" ]; then
    local waited=0
    while ! grep -q "$marker" "$WORK/out.log" 2>/dev/null; do
      sleep 0.2
      waited=$((waited + 1))
      [ "$waited" -gt 100 ] && break
    done
    sleep 0.5
    kill -TERM "$pid" 2>/dev/null
  fi

  wait "$pid"
  RC=$?
  ended="$(date +%s)"
  ELAPSED=$((ended - started))
  OUT="$(cat "$WORK/out.log")"
  CALLS="$(cat "$STUB_LOG")"
  LOCAL_DIFF="$(diff -r "$WORK/jobs" "$WORK/local/results/jobs" 2>&1)"
  LOCAL_RC=$?
  GCS_DIFF="$(diff -r "$WORK/jobs" "$WORK/gcs/bucket/runs/run-x/jobs" 2>&1)"
  GCS_RC=$?
  # What the upload would carry: gcloud stands in without copying, so JOBS_DIR is listed instead.
  JOBS_FILES="$(cd "$WORK/jobs" && find . -type f | sort)"
  UPLOADED_RUNNER_OUTPUT="$(cat "$WORK/gcs/bucket/runs/run-x/jobs/runner-output.log" 2>/dev/null)"
  pkill -KILL -f "$WORK/bin/harbor-stub" >/dev/null 2>&1
  rm -rf "$WORK"
}

uploads() { printf '%s\n' "$CALLS" | grep -c 'gcloud storage cp' || true; }
gcloud_storage_calls() { printf '%s\n' "$CALLS" | grep -c '^gcloud storage' || true; }
harbor_ran() { printf '%s\n' "$CALLS" | grep -q '^harbor-stub ran$'; }

# Run details read this exact path, so the full command is pinned.
EXPECTED_CP() { echo "gcloud storage cp -r $1 gs://bucket/runs/run-x/"; }

run_case wedged
[ "$(uploads)" = 1 ] || fail "중단 경로에서 업로드가 1회가 아님: $(uploads)회
$CALLS"
printf '%s\n' "$CALLS" | grep -q "storage cp -r .* gs://bucket/runs/run-x/$" ||
  fail "중단 경로의 업로드 대상이 다름: $CALLS"
[ "$RC" = 143 ] || fail "중단 경로의 종료 코드가 143(128+SIGTERM)이 아님: $RC"
printf '%s\n' "$CALLS" | grep -q "^timeout -k 5 90$" ||
  fail "중단 경로의 업로드에 상한이 걸리지 않음: $CALLS"
[ "$ELAPSED" -lt "$GRACE_PERIOD_SEC" ] ||
  fail "중단 처리가 유예 시간을 넘김: ${ELAPSED}초 >= ${GRACE_PERIOD_SEC}초"

# -k adds to the limit, so the worst case is their sum.
budget="$(printf '%s\n' "$CALLS" | sed -n 's/^timeout -k \([0-9]*\) \([0-9]*\)$/\1 \2/p' | head -1)"
if [ -n "$budget" ]; then
  kill_after="${budget% *}"
  budget_sec="${budget#* }"
  [ "$((budget_sec + kill_after))" -lt "$GRACE_PERIOD_SEC" ] ||
    fail "업로드 상한이 유예 시간 안에 들어오지 않음: $budget_sec+$kill_after >= $GRACE_PERIOD_SEC"
fi

run_case ok
[ "$RC" = 0 ] || fail "정상 종료의 종료 코드가 0 이 아님: $RC"
[ "$(uploads)" = 1 ] || fail "정상 종료에서 업로드가 1회가 아님: $(uploads)회"
printf '%s\n' "$CALLS" | grep -Fqx "$(EXPECTED_CP "$WORK/jobs")" ||
  fail "정상 종료의 업로드 명령이 바뀜: $CALLS"
printf '%s\n' "$CALLS" | grep -q '^timeout' &&
  fail "정상 종료 경로에 상한이 걸림(느린 업로드가 여기서 새로 잘린다): $CALLS"

for stage in kubeconfig harbor final_upload; do
  printf '%s\n' "$OUT" | grep -Eq "stage=$stage elapsed_sec=[0-9]+ rc=0" ||
    fail "$stage 성공 측정이 없음: $OUT"
done

run_case ok STUB_GCLOUD_CRED_RC=7
[ "$RC" = 7 ] || fail "kubeconfig 실패 코드가 바뀜: $RC"
[ "$(uploads)" = 0 ] || fail "설정 실패 뒤 업로드했음: $CALLS"
printf '%s\n' "$OUT" | grep -Eq 'stage=kubeconfig elapsed_sec=[0-9]+ rc=7' ||
  fail "설정 실패 측정이 없음: $OUT"

run_case fail
[ "$RC" = 3 ] || fail "harbor 실패의 종료 코드가 그대로 나가지 않음: $RC"
[ "$(uploads)" = 1 ] || fail "harbor 실패에서 업로드가 1회가 아님: $(uploads)회"

run_case fail STUB_GCLOUD_CP_RC=1
[ "$RC" = 3 ] || fail "업로드 실패가 정상 경로의 종료 코드를 덮음: $RC(3 이어야 한다)"
printf '%s\n' "$OUT" | grep -q '업로드 실패(비치명)' ||
  fail "업로드 실패가 비치명으로 기록되지 않음: $OUT"

printf '%s\n' "$OUT" | grep -Eq 'stage=final_upload elapsed_sec=[0-9]+ rc=1' ||
  fail "업로드 실패 측정이 없음: $OUT"

run_case wedged STUB_GCLOUD_CP_RC=1
[ "$RC" = 143 ] || fail "업로드 실패가 중단 경로의 종료 코드를 덮음: $RC(143 이어야 한다)"

run_case ok GCS_RESULT_PREFIX=
[ "$RC" = 0 ] || fail "접두사가 없을 때 종료 코드가 0 이 아님: $RC"
[ "$(uploads)" = 0 ] || fail "접두사가 없는데 업로드했음: $CALLS"

# The server reads `<prefix>/jobs/<run_id>/`, so file:// keeps the GCS layout.
LOCAL_RESULTS='GCS_RESULT_PREFIX=file://@WORK@/local/results'
run_case ok "$LOCAL_RESULTS"
[ "$RC" = 0 ] || fail "file:// results: exit code is not 0: $RC
$OUT"
[ "$LOCAL_RC" = 0 ] || fail "file:// results: jobs/ does not hold JOBS_DIR as is: $LOCAL_DIFF"
[ "$(gcloud_storage_calls)" = 0 ] || fail "file:// results called gcloud storage: $CALLS"
printf '%s\n' "$OUT" | grep -Eq 'stage=final_upload elapsed_sec=[0-9]+ rc=0' ||
  fail "file:// results: no successful final_upload timing: $OUT"

run_case wedged "$LOCAL_RESULTS"
[ "$RC" = 143 ] || fail "file:// results on SIGTERM: exit code is not 143: $RC"
[ "$LOCAL_RC" = 0 ] || fail "file:// results on SIGTERM: files so far are missing: $LOCAL_DIFF"
[ "$(gcloud_storage_calls)" = 0 ] || fail "file:// results on SIGTERM called gcloud storage: $CALLS"
printf '%s\n' "$CALLS" | grep -q "^timeout -k $UPLOAD_KILL_AFTER_SEC $UPLOAD_BUDGET_SEC$" ||
  fail "file:// results on SIGTERM: the write is not bounded by the upload budget: $CALLS"
[ "$((UPLOAD_BUDGET_SEC + UPLOAD_KILL_AFTER_SEC))" -lt "$GRACE_PERIOD_SEC" ] ||
  fail "upload budget does not fit the grace period"
[ "$ELAPSED" -lt "$GRACE_PERIOD_SEC" ] ||
  fail "file:// results on SIGTERM took past the grace period: ${ELAPSED}s"

for unwritable in 'GCS_RESULT_PREFIX=file://@WORK@/blocker/results' \
  'GCS_SPAN_PREFIX=file://@WORK@/blocker/spans' \
  'GCS_RESULT_PREFIX=file://relative/results'; do
  run_case ok "$unwritable"
  [ "$RC" != 0 ] || fail "unwritable $unwritable: exit code is 0"
  harbor_ran && fail "unwritable $unwritable: the command ran anyway: $CALLS"
  printf '%s\n' "$OUT" | grep -q "cannot write to file://" ||
    fail "unwritable $unwritable: the error does not name the path: $OUT"
done

run_case ok 'GCS_SPAN_PREFIX=file://@WORK@/local/spans'
[ "$RC" = 0 ] && harbor_ran || fail "writable span directory stopped the run: $RC
$OUT"

for mode in ok wedged; do
  run_case "$mode" HARBOR_ENVIRONMENT=kubernetes
  [ "$(gcloud_storage_calls)" = 0 ] ||
    fail "kubernetes ($mode): gcloud storage was called: $CALLS"
  [ "$GCS_RC" = 0 ] ||
    fail "kubernetes ($mode): the bucket does not hold jobs/<run_id>/... as in JOBS_DIR: $GCS_DIFF
$CALLS"
done

run_case ok HARBOR_ENVIRONMENT=gke
printf '%s\n' "$CALLS" | grep -Fqx "$(EXPECTED_CP "$WORK/jobs")" ||
  fail "HARBOR_ENVIRONMENT=gke changed the upload command: $CALLS"

FIXTURE_FILES="$(printf '%s\n' ./run-x/job.log ./run-x/log-summary-date-ranges/result.json | sort)"
for mode in ok wedged; do
  run_case "$mode" HARBOR_ENVIRONMENT=gke
  [ "$JOBS_FILES" = "$FIXTURE_FILES" ] ||
    fail "gke ($mode): the uploaded files changed: $JOBS_FILES"
done
run_case ok "$LOCAL_RESULTS"
[ "$JOBS_FILES" = "$FIXTURE_FILES" ] || fail "gke file://: the uploaded files changed: $JOBS_FILES"

# The runner's own lines up to the final upload ride that upload under kubernetes.
for mode in ok fail wedged; do
  run_case "$mode" HARBOR_ENVIRONMENT=kubernetes
  label="kubernetes runner output ($mode)"
  [ -n "$UPLOADED_RUNNER_OUTPUT" ] || fail "$label: runner-output.log was not uploaded: $JOBS_FILES"
  for line in '^\[harbor-runner [0-9:]*\] job.yaml' '^\[harbor-runner [0-9:]*\] 실행:' \
    '^harbor-stub stdout line$' '^harbor-stub stderr line$'; do
    printf '%s\n' "$UPLOADED_RUNNER_OUTPUT" | grep -q "$line" ||
      fail "$label: no line matching $line in:
$UPLOADED_RUNNER_OUTPUT"
  done
  printf '%s\n' "$UPLOADED_RUNNER_OUTPUT" | grep -q 'stage=final_upload' &&
    fail "$label: holds a line printed after the upload started"
  printf '%s\n' "$OUT" | grep -Eq 'stage=final_upload elapsed_sec=[0-9]+ rc=0' ||
    fail "$label: the pod log lost the final_upload line: $OUT"
  printf '%s\n' "$OUT" | grep -q '^harbor-stub stderr line$' ||
    fail "$label: the pod log lost harbor's stderr: $OUT"
done
run_case ok HARBOR_ENVIRONMENT=kubernetes
for text in "$UPLOADED_RUNNER_OUTPUT" "$OUT"; do
  last_harbor="$(printf '%s\n' "$text" | grep -n '^harbor-stub stdout line$' | cut -d: -f1)"
  exit_line="$(printf '%s\n' "$text" | grep -n '종료 코드 0' | cut -d: -f1)"
  [ -n "$last_harbor" ] && [ -n "$exit_line" ] && [ "$last_harbor" -lt "$exit_line" ] ||
    fail "kubernetes runner output: harbor's lines do not come before the exit code line: $text"
done
run_case lingering HARBOR_ENVIRONMENT=kubernetes
late_line="$(printf '%s\n' "$UPLOADED_RUNNER_OUTPUT" | grep -n '^harbor-stub late line$' | cut -d: -f1)"
exit_line="$(printf '%s\n' "$UPLOADED_RUNNER_OUTPUT" | grep -n '종료 코드 0' | cut -d: -f1)"
[ -n "$late_line" ] && [ -n "$exit_line" ] && [ "$late_line" -lt "$exit_line" ] ||
  fail "kubernetes runner output: a line still on its way is not before the exit code line:
$UPLOADED_RUNNER_OUTPUT"
run_case ok HARBOR_ENVIRONMENT=kubernetes
printf '%s\n' "$UPLOADED_RUNNER_OUTPUT" | grep -q 'stage=harbor elapsed_sec=[0-9]* rc=0' ||
  fail "kubernetes runner output: no harbor timing line: $UPLOADED_RUNNER_OUTPUT"
run_case wedged HARBOR_ENVIRONMENT=kubernetes
[ "$(printf '%s\n' "$CALLS" | grep -c '^gcs-sdk ' || true)" -ge 1 ] && [ "$RC" = 143 ] ||
  fail "kubernetes on SIGTERM: rc $RC, calls $CALLS"
printf '%s\n' "$UPLOADED_RUNNER_OUTPUT" | grep -q 'SIGTERM' ||
  fail "kubernetes on SIGTERM: runner output lacks the SIGTERM line: $UPLOADED_RUNNER_OUTPUT"
[ "$ELAPSED" -lt "$GRACE_PERIOD_SEC" ] || fail "kubernetes on SIGTERM took ${ELAPSED}s"

# A runner output that cannot be written or copied changes neither the exit code nor the upload.
run_case wedged HARBOR_ENVIRONMENT=kubernetes 'HARBOR_RUNNER_OUTPUT_PATH=@WORK@/blocker/out.log'
[ "$RC" = 143 ] || fail "unsaved runner output on SIGTERM: exit code $RC: $OUT"
printf '%s\n' "$OUT" | grep -q 'entrypoint.sh: line' &&
  fail "unsaved runner output on SIGTERM: bash errors reached the pod log: $OUT"
[ "$GCS_RC" = 0 ] || fail "unsaved runner output on SIGTERM: the upload changed: $GCS_DIFF"

for mode in ok fail; do
  run_case "$mode" HARBOR_ENVIRONMENT=kubernetes 'HARBOR_RUNNER_OUTPUT_PATH=@WORK@/blocker/out.log'
  expected_rc=0
  [ "$mode" = fail ] && expected_rc=3
  [ "$RC" = "$expected_rc" ] ||
    fail "unsaved runner output ($mode): exit code $RC, expected $expected_rc: $OUT"
  [ -z "$UPLOADED_RUNNER_OUTPUT" ] || fail "unsaved runner output ($mode): a file was uploaded"
  [ "$GCS_RC" = 0 ] || fail "unsaved runner output ($mode): the upload changed: $GCS_DIFF"
  printf '%s\n' "$JOBS_FILES" | grep -qx './run-x/job.log' ||
    fail "unsaved runner output ($mode): job.log was not uploaded: $JOBS_FILES"
  printf '%s\n' "$OUT" | grep -q 'entrypoint.sh: line' &&
    fail "unsaved runner output ($mode): bash errors reached the pod log: $OUT"
  printf '%s\n' "$OUT" | grep -q 'runner output: copy failed (non-fatal)' ||
    fail "unsaved runner output ($mode): the failure was not logged: $OUT"
  printf '%s\n' "$OUT" | grep -Eq 'stage=final_upload elapsed_sec=[0-9]+ rc=0' ||
    fail "unsaved runner output ($mode): the upload did not succeed: $OUT"
done

# Checked by source order: a missing setup trap shows only when the script is PID 1, and as a
# normal child the default disposition exits with 143 either way.
trap_line="$(grep -n "^trap " "$ENTRYPOINT" | head -1 | cut -d: -f1)"
setup_line="$(grep -n "^gcloud container clusters get-credentials" "$ENTRYPOINT" | cut -d: -f1)"
if [ -z "$trap_line" ] || [ -z "$setup_line" ]; then
  fail "trap 또는 설정 호출을 찾지 못함: trap=${trap_line:-없음} setup=${setup_line:-없음}"
elif [ "$trap_line" -ge "$setup_line" ]; then
  fail "설정 구간이 trap 밖에 있음: trap 이 ${trap_line}줄, 설정 호출이 ${setup_line}줄"
fi

# GCS_RESULT_PREFIX is unset to isolate the setup; uploads under kubernetes are covered above.
run_case ok HARBOR_ENVIRONMENT=kubernetes -HARBOR_GKE_CLUSTER -HARBOR_GKE_REGION \
  -HARBOR_GKE_PROJECT -GCS_RESULT_PREFIX
[ "$RC" = 0 ] || fail "kubernetes: exit code is not 0: $RC
$OUT"
gcloud_calls="$(printf '%s\n' "$CALLS" | grep -c '^gcloud ' || true)"
[ "$gcloud_calls" = 0 ] || fail "kubernetes: gcloud was called ${gcloud_calls} time(s): $CALLS"
printf '%s\n' "$CALLS" | grep -q '^harbor-stub' ||
  fail "kubernetes: the given command did not run: $CALLS"

run_case ok HARBOR_ENVIRONMENT=kubernetes -GCS_RESULT_PREFIX
[ "$RC" = 0 ] || fail "kubernetes with HARBOR_GKE_* set: exit code is not 0: $RC"
printf '%s\n' "$CALLS" | grep -q '^gcloud ' &&
  fail "kubernetes with HARBOR_GKE_* set: gcloud was called: $CALLS"

run_case ok HARBOR_ENVIRONMENT=gke
[ "$RC" = 0 ] || fail "gke: exit code is not 0: $RC"
credentials="$(printf '%s\n' "$CALLS" | grep -c '^gcloud container clusters get-credentials c ' || true)"
[ "$credentials" = 1 ] || fail "gke: get-credentials was called ${credentials} time(s): $CALLS"
printf '%s\n' "$CALLS" | grep -q '^harbor-stub' || fail "gke: the given command did not run: $CALLS"

run_case ok HARBOR_ENVIRONMENT=gke -HARBOR_GKE_CLUSTER
[ "$RC" != 0 ] || fail "gke without HARBOR_GKE_CLUSTER did not fail"
printf '%s\n' "$CALLS" | grep -q . && fail "gke without HARBOR_GKE_CLUSTER ran something: $CALLS"
run_case ok HARBOR_ENVIRONMENT=docker
[ "$RC" = 2 ] || fail "unknown HARBOR_ENVIRONMENT: exit code is not 2: $RC"
printf '%s\n' "$CALLS" | grep -q . && fail "unknown HARBOR_ENVIRONMENT ran something: $CALLS"

for line in "${failures[@]:-}"; do
  [ -n "$line" ] && echo "FAIL: $line"
done
if [ "${#failures[@]}" -gt 0 ]; then
  exit 1
fi
echo "OK: 중단 업로드, 정상 경로 불변, 종료 코드 보존, 1회 업로드, 유예 안 상한"
