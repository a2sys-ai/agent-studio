#!/usr/bin/env bash
# harbor-runner entrypoint: runs the harbor command in "$@" and stores the artifacts under
# GCS_RESULT_PREFIX (gs:// or file://), including after SIGTERM.
set -euo pipefail

# Under `kubernetes` each line is also appended to the runner output file until the final upload.
log() {
  local line
  line="[harbor-runner $(date -u +%H:%M:%S)] $*"
  echo "$line"
  if [ -n "${runner_output_open:-}" ]; then
    { echo "$line" >>"$RUNNER_OUTPUT_PATH"; } 2>/dev/null || true
  fi
}

: "${HARBOR_JOB_CONFIG:?job.yaml 본문(env)이 필요하다}"

# `kubernetes` uses the runner pod's ServiceAccount and needs no gcloud.
HARBOR_ENVIRONMENT="${HARBOR_ENVIRONMENT:-gke}"
case "$HARBOR_ENVIRONMENT" in
  gke)
    : "${HARBOR_GKE_CLUSTER:?클러스터 이름이 필요하다}"
    : "${HARBOR_GKE_REGION:?리전이 필요하다}"
    : "${HARBOR_GKE_PROJECT:?GCP 프로젝트가 필요하다}"
    ;;
  kubernetes) ;;
  *)
    log "unknown HARBOR_ENVIRONMENT: $HARBOR_ENVIRONMENT (expected gke or kubernetes)"
    exit 2
    ;;
esac

CONFIG_PATH="${HARBOR_JOB_CONFIG_PATH:-/workspace/job.yaml}"
JOBS_DIR="${HARBOR_JOBS_DIR:-/workspace/jobs}"

# Upload budget on termination, inside the 120 s grace period `services/bench.py` gives the pod;
# the rest covers starting the uploader and exiting before SIGKILL.
UPLOAD_BUDGET_SEC=90
UPLOAD_KILL_AFTER_SEC=5

# Uploads without gcloud go through `plugins/gcs_upload.py` in harbor's tool environment.
UPLOAD_PYTHON="${HARBOR_UPLOAD_PYTHON:-/opt/uv-tools/harbor/bin/python}"

# The kernel drops default-disposition signals for PID 1, so setup needs its own trap.
trap 'log "설정 중 SIGTERM. 올릴 산출물이 없어 그대로 끝낸다"; exit 143' TERM

# JobRequest has no volume or configMap fields, so job.yaml arrives as an env var.
mkdir -p "$(dirname "$CONFIG_PATH")" "$JOBS_DIR"

# Under `kubernetes` the runner's own lines and harbor's stdout and stderr also go to a file that
# rides the final upload: Harbor's job.log lacks them, and the pod log goes with the Job's TTL.
RUNNER_OUTPUT_FILE=runner-output.log
RUNNER_OUTPUT_PATH="${HARBOR_RUNNER_OUTPUT_PATH:-$(dirname "$CONFIG_PATH")/$RUNNER_OUTPUT_FILE}"
runner_output_open=""
runner_output_pids=()
if [ "$HARBOR_ENVIRONMENT" = kubernetes ]; then
  runner_output_open=1
fi
printf '%s' "$HARBOR_JOB_CONFIG" >"$CONFIG_PATH"
log "job.yaml 기록: $CONFIG_PATH ($(wc -c <"$CONFIG_PATH") bytes)"

# harbor's gke provider requires a kubeconfig file and ignores the in-cluster ServiceAccount.
# The gke branch stays at column 0: test_entrypoint.sh locates the call by `^gcloud container`.
if [ "$HARBOR_ENVIRONMENT" = gke ]; then
log "kubeconfig 생성: $HARBOR_GKE_CLUSTER ($HARBOR_GKE_REGION)"
kubeconfig_started=$SECONDS
kubeconfig_rc=0
gcloud container clusters get-credentials "$HARBOR_GKE_CLUSTER" \
  --region "$HARBOR_GKE_REGION" \
  --project "$HARBOR_GKE_PROJECT" || kubeconfig_rc=$?
log "[timing] stage=kubeconfig elapsed_sec=$((SECONDS - kubeconfig_started)) rc=$kubeconfig_rc"
if [ "$kubeconfig_rc" -ne 0 ]; then
  exit "$kubeconfig_rc"
fi
else
  log "HARBOR_ENVIRONMENT=kubernetes: using the pod's ServiceAccount, no kubeconfig"
fi

# The arguments are prefixed to the uploader command (`timeout` on termination).
# TERM is ignored so a signal during the upload does not start a second upload.
upload_results() {
  trap '' TERM

  if [ -z "${GCS_RESULT_PREFIX:-}" ]; then
    log "GCS_RESULT_PREFIX 없음, 업로드 생략"
    return 0
  fi

  save_runner_output
  log "결과 업로드: $JOBS_DIR → $GCS_RESULT_PREFIX/"
  # An upload failure is not fatal so that the exit code stays harbor's.
  local upload_started=$SECONDS upload_rc=0
  if uploads_with_gcloud "$GCS_RESULT_PREFIX"; then
    "$@" gcloud storage cp -r "$JOBS_DIR" "$GCS_RESULT_PREFIX/" || upload_rc=$?
  else
    "$@" "$UPLOAD_PYTHON" -m plugins.gcs_upload upload "$JOBS_DIR" "$GCS_RESULT_PREFIX/" ||
      upload_rc=$?
  fi
  log "[timing] stage=final_upload elapsed_sec=$((SECONDS - upload_started)) rc=$upload_rc"
  if [ "$upload_rc" -ne 0 ]; then
    log "결과 업로드 실패(비치명)"
  fi
}

# Copies the runner's output so far into JOBS_DIR; lines after this go to the pod log only.
# On SIGTERM harbor may still hold the tee copies open, so the file is copied once it stops
# growing, keeping the upload budget whole.
save_runner_output() {
  [ -n "$runner_output_open" ] || return 0
  runner_output_open=""
  if [ -z "${harbor_exited:-}" ]; then
    local tries=0 size="" last=""
    while [ "$tries" -lt 20 ]; do
      size="$({ wc -c <"$RUNNER_OUTPUT_PATH"; } 2>/dev/null || true)"
      [ "$tries" -gt 0 ] && [ "$size" = "$last" ] && break
      last="$size"
      sleep 0.1
      tries=$((tries + 1))
    done
  fi
  if ! cp -- "$RUNNER_OUTPUT_PATH" "$JOBS_DIR/$RUNNER_OUTPUT_FILE"; then
    log "runner output: copy failed (non-fatal)"
  fi
}

# Waits up to 2 s for the tee copies to pass on harbor's last lines, so the runner's own lines that
# follow come after them; they end once harbor and anything it left behind close their output.
drain_runner_output() {
  local tries=0
  while [ "$tries" -lt 20 ] && runner_output_copying; do
    sleep 0.1
    tries=$((tries + 1))
  done
}

runner_output_copying() {
  local pid
  for pid in "${runner_output_pids[@]}"; do
    if kill -0 "$pid" 2>/dev/null; then
      return 0
    fi
  done
  return 1
}

# Only GKE runner images ship gcloud.
uploads_with_gcloud() {
  case "$1" in
    file://*) return 1 ;;
  esac
  [ "${HARBOR_ENVIRONMENT:-gke}" = gke ]
}

# Uploads without waiting for harbor, since a stuck harbor outlasts the grace period; each
# finished trial's result.json is already on disk. Task pods go with this pod as their owner.
on_terminate() {
  log "SIGTERM 수신. harbor 반환을 기다리지 않고 지금까지의 산출물을 올린다."
  upload_results timeout -k "$UPLOAD_KILL_AFTER_SEC" "$UPLOAD_BUDGET_SEC"
  log "중단 처리 완료"
  exit 143
}

# Otherwise an unwritable file:// directory shows up only as missing results after the run.
for prefix_env in GCS_RESULT_PREFIX GCS_SPAN_PREFIX; do
  prefix="${!prefix_env:-}"
  case "$prefix" in
    file://*)
      if ! "$UPLOAD_PYTHON" -m plugins.gcs_upload check "$prefix"; then
        log "$prefix_env: cannot write to $prefix, not starting harbor"
        exit 1
      fi
      ;;
  esac
done

log "실행: $*"
# bash defers traps until a foreground child finishes, but `wait` returns on a signal.
trap on_terminate TERM
harbor_started=$SECONDS
# Only harbor's output goes through tee: a tee still holding lines when PID 1 exits is killed with
# them, so the exits before this point keep writing to the pod log directly.
if [ -n "$runner_output_open" ]; then
  exec 5> >(tee -a "$RUNNER_OUTPUT_PATH")
  runner_output_pids+=("$!")
  exec 6> >(tee -a "$RUNNER_OUTPUT_PATH" >&2 5>&-)
  runner_output_pids+=("$!")
  "$@" >&5 2>&6 5>&- 6>&- &
  harbor_pid=$!
  exec 5>&- 6>&-
else
  "$@" &
  harbor_pid=$!
fi

rc=0
wait "$harbor_pid" || rc=$?
harbor_elapsed=$((SECONDS - harbor_started))
harbor_exited=1
drain_runner_output
log "종료 코드 $rc"
log "[timing] stage=harbor elapsed_sec=$harbor_elapsed rc=$rc"

upload_results

exit "$rc"
