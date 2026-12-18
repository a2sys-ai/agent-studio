#!/bin/sh
# Uninstalls one release of the agent-studio chart and prints what is left and how to delete it.
#
# By default the data stays: the release's Secret with the two keys and the database password,
# the bundled PostgreSQL's PersistentVolumeClaim and, with Runs on, the claim of the Runs'
# results, so installing the same release name again in the same namespace finds the data and
# can read it. --delete-data deletes them together. An external database (externalDatabase.url)
# and a claim given as runs.storage.existingClaim are never touched.
#
# The runner Jobs the release's server started are deleted in any case, with their pods, the
# task pods and the Run's Secret: a Run left running keeps calling its model.
#
# Only this release's objects are deleted, never those of another release in the namespace.
# Running it again after the release is gone finds what is left, so a later --delete-data works.
# Needs helm and kubectl with a current context.
#
# Run: sh deploy/helm/uninstall.sh [--delete-data] [--namespace NAMESPACE] RELEASE
set -eu

usage() {
  echo "usage: sh $0 [--delete-data] [--namespace NAMESPACE] RELEASE" >&2
  exit 2
}

delete_data=false
ns=
release=
while [ "$#" -gt 0 ]; do
  case $1 in
    --delete-data) delete_data=true ;;
    -n | --namespace)
      [ "$#" -ge 2 ] || usage
      ns=$2
      shift
      ;;
    --namespace=*) ns=${1#*=} ;;
    -h | --help) usage ;;
    -*) usage ;;
    *)
      [ -z "$release" ] || usage
      release=$1
      ;;
  esac
  shift
done
[ -n "$release" ] || usage
# The name goes into a kubectl template and label selectors below.
if ! printf '%s' "$release" | grep -Eqx '[a-z0-9]([-a-z0-9]*[a-z0-9])?([.][a-z0-9]([-a-z0-9]*[a-z0-9])?)*'; then
  echo "error: $release is not a Helm release name" >&2
  exit 2
fi
if [ -z "$ns" ]; then
  ns=$(kubectl config view --minify -o 'jsonpath={..namespace}')
  ns=${ns:-default}
fi
k() { kubectl --namespace "$ns" "$@"; }

# Objects Helm keeps after uninstall still carry the release-name annotation it set.
release_secrets() {
  k get secrets -l app.kubernetes.io/managed-by=Helm -o go-template='{{range .items}}{{$name := .metadata.name}}{{with .metadata.annotations}}{{if eq (index . "meta.helm.sh/release-name" | printf "%v") "'"$release"'"}}{{$name}}{{"\n"}}{{end}}{{end}}{{end}}'
}
# The StatefulSet's volumeClaimTemplates give each claim the release's instance label.
release_pvcs() {
  k get persistentvolumeclaims \
    -l "app.kubernetes.io/instance=$release,app.kubernetes.io/component=postgresql" \
    -o 'jsonpath={range .items[*]}{.metadata.name}{"\n"}{end}'
}
# The claim the chart creates for the Runs' results. runs.storage.existingClaim is not one.
release_runs_pvcs() {
  k get persistentvolumeclaims \
    -l "app.kubernetes.io/instance=$release,app.kubernetes.io/component=runs" \
    -o 'jsonpath={range .items[*]}{.metadata.name}{"\n"}{end}'
}
# server_env <name>: a setting of the release's server, as the chart renders it.
server_env() {
  k get deployments -l "app.kubernetes.io/instance=$release,app.kubernetes.io/component=server" \
    -o "jsonpath={range .items[*].spec.template.spec.containers[*].env[?(@.name==\"$1\")]}{.value}{\"\n\"}{end}"
}
# The runner ServiceAccount's name as the chart makes it without nameOverride or
# fullnameOverride, for a release that is gone or has Runs off now.
default_runner_account() {
  case $release in
    *agent-studio*) full=$release ;;
    *) full=$release-agent-studio ;;
  esac
  full=$(printf '%s' "$full" | cut -c1-63)
  full=$(printf '%s' "${full%-}" | cut -c1-56)
  printf '%s-runner\n' "${full%-}"
}
in_list() {
  for item in $2; do
    [ "$item" = "$1" ] && return 0
  done
  return 1
}

# Strips the user and password: host:port/database.
db_location() {
  rest=${1#*://}
  rest=${rest##*@}
  printf '%s' "${rest%%\?*}"
}

# Read before helm uninstall deletes the StatefulSet.
secrets=$(release_secrets)
pvcs=$(release_pvcs)
statefulsets=$(k get statefulsets \
  -l "app.kubernetes.io/instance=$release,app.kubernetes.io/component=postgresql" \
  -o 'jsonpath={range .items[*]}{.metadata.name}{"\n"}{end}')
runs_pvcs=$(release_runs_pvcs)

# The server labels a runner Job only with its Run's id, so the Job's ServiceAccount is what
# tells this release's Jobs from another release's. The chart's default name stands in when
# the server is gone, unless that ServiceAccount exists: it then belongs to another release.
runner_accounts=$(server_env K8S_JOB_SERVICE_ACCOUNT)
server_accounts=$runner_accounts
fallback=$(default_runner_account)
if ! in_list "$fallback" "$runner_accounts" &&
  [ -z "$(k get serviceaccount "$fallback" --ignore-not-found -o name 2>/dev/null || echo unknown)" ]; then
  runner_accounts="$runner_accounts $fallback"
fi
# A results claim the server uses that the chart did not create: runs.storage.existingClaim.
existing_claims=
for claim in $(server_env K8S_JOB_STORAGE_CLAIM); do
  in_list "$claim" "$runs_pvcs $existing_claims" && continue
  k get persistentvolumeclaim "$claim" >/dev/null 2>&1 && existing_claims="$existing_claims $claim"
done

# The database the release points at: external unless it is the bundled PostgreSQL. Its
# Service is named like templates/_helpers.tpl names it from the Secret's name, and like the
# StatefulSet, whose claims are data-<StatefulSet>-<ordinal>.
external=
for secret in $secrets; do
  url=$(k get secret "$secret" -o 'jsonpath={.data.DATABASE_URL}' | base64 -d)
  [ -n "$url" ] || continue
  location=$(db_location "$url")
  host=${location%%[:/]*}
  prefix=$(printf '%s' "$secret" | cut -c1-41)
  bundled=false
  [ "$host" = "${prefix%-}-postgresql" ] && bundled=true
  for sts in $statefulsets; do
    [ "$host" = "$sts" ] && bundled=true
  done
  for pvc in $pvcs; do
    case $pvc in "data-$host-"*) bundled=true ;; esac
  done
  [ "$bundled" = true ] || external=$location
done

gone=false
# Only "not found" means the release is gone. Any other failure, such as an unreachable
# cluster or a denied request, stops here, or --delete-data would delete a running release's data.
if status=$(helm status "$release" --namespace "$ns" 2>&1); then
  # --wait so the database pod is gone and no longer holds its claim.
  helm uninstall "$release" --namespace "$ns" --wait --timeout 5m >/dev/null
  echo "Uninstalled release $release from namespace $ns."
elif printf '%s' "$status" | grep -q 'release: not found'; then
  # Helm finds no release, yet its workloads run: installed with another Helm storage driver.
  # Stop with or without --delete-data, so it is never reported as uninstalled.
  running=$(k get deployments,statefulsets -l "app.kubernetes.io/instance=$release" -o name)
  if [ -n "$running" ]; then
    echo "error: Helm finds no release $release, but its workloads still run in namespace $ns, so nothing was deleted:" >&2
    printf '  %s\n' $running >&2
    exit 1
  fi
  echo "Release $release is not installed in namespace $ns."
  gone=true
else
  echo "error: helm status $release failed, so nothing was deleted: $status" >&2
  exit 1
fi

# The server is gone now and starts no more Jobs. Each task pod and its NetworkPolicy go with
# the runner pod that owns them; the task pods are deleted right away as well, since the
# runner pod may take its grace period to stop.
if ! jobs=$(k get jobs -o go-template='{{range .items}}{{or .spec.template.spec.serviceAccountName "-"}} {{.metadata.name}} {{with .metadata.labels}}{{or (index . "run-id") "-"}}{{else}}-{{end}}{{"\n"}}{{end}}' 2>/dev/null); then
  # A release that never had Runs on has no Jobs, and its user may not be allowed to list them.
  if [ -n "$server_accounts$runs_pvcs" ]; then
    echo "warning: cannot list the Jobs in namespace $ns, so runner Jobs of release $release may still run." >&2
  fi
  jobs=
fi
deleted_jobs=
other_accounts=
while read -r account job run; do
  [ -n "$job" ] || continue
  if ! in_list "$account" "$runner_accounts"; then
    if [ "$run" != - ] && ! in_list "$account" "$other_accounts"; then
      other_accounts="$other_accounts $account"
    fi
    continue
  fi
  k delete job "$job" --ignore-not-found --wait=false >/dev/null
  k delete pods -l "job-name=$job" --ignore-not-found --wait=false >/dev/null
  if [ "$run" != - ]; then
    k delete pods -l "studio_run=$run" --ignore-not-found --wait=false >/dev/null
    k delete secrets -l "run-id=$run" --ignore-not-found >/dev/null
  fi
  deleted_jobs="$deleted_jobs $job:$run"
done <<EOF_JOBS
$jobs
EOF_JOBS
# Once the release is gone, only the default name was looked for, which a release installed
# with nameOverride or fullnameOverride does not use. Its results claim shows it had Runs on.
if [ "$gone" = true ] && [ -n "$runs_pvcs" ] && [ -z "$deleted_jobs" ] && [ -n "$other_accounts" ]; then
  if in_list "$fallback" "$runner_accounts"; then
    echo "note: release $release is gone, so its runner Jobs were looked for only under the chart's default ServiceAccount name $fallback." >&2
  else
    echo "note: release $release is gone, and the chart's default ServiceAccount name $fallback belongs to another release, so no runner Job was looked for." >&2
  fi
  echo "note: Jobs of Runs in namespace $ns run as:$other_accounts. If release $release was installed with nameOverride or fullnameOverride, the Jobs running as its runner ServiceAccount are its own; delete them with kubectl delete job." >&2
fi
# One wait for all of them, up to 3 minutes: a runner pod gets 120 seconds to store what its
# Run has so far.
pods=
for entry in $deleted_jobs; do
  job=${entry%%:*}
  run=${entry#*:}
  pods="$pods $(k get pods -l "job-name=$job" -o name)"
  [ "$run" = - ] || pods="$pods $(k get pods -l "studio_run=$run" -o name)"
done
case $pods in
  *[!\ ]*) k wait --for=delete $pods --timeout 3m >/dev/null 2>&1 || true ;;
esac
for entry in $deleted_jobs; do
  job=${entry%%:*}
  run=${entry#*:}
  left=$(k get pods -l "job-name=$job" -o name 2>/dev/null || true)
  [ "$run" = - ] || left="$left$(k get pods -l "studio_run=$run" -o name 2>/dev/null || true)"
  if [ -n "$left" ]; then
    echo "Deleted runner Job $job; its pods are still stopping."
  elif [ "$run" = - ]; then
    echo "Deleted runner Job $job with its pods."
  else
    echo "Deleted runner Job $job with its pods, and its Run's task pods and Secret."
  fi
  # A task pod the runner created while it stopped.
  [ "$run" = - ] || k delete pods -l "studio_run=$run" --ignore-not-found --wait=false >/dev/null
done

# Any claim the StatefulSet created after the first read.
pvcs=$(release_pvcs)
secrets=$(release_secrets)
runs_pvcs=$(release_runs_pvcs)

# retained_volume <claim>: the claim's volume, when its reclaim policy is Retain.
retained_volume() {
  pv=$(k get persistentvolumeclaim "$1" -o 'jsonpath={.spec.volumeName}')
  [ -n "$pv" ] || return 0
  policy=$(kubectl get persistentvolume "$pv" -o 'jsonpath={.spec.persistentVolumeReclaimPolicy}' 2>/dev/null || true)
  [ "$policy" != Retain ] || printf ' %s' "$pv"
}

retained=
retained_runs=
if [ "$delete_data" = true ] && [ -n "$pvcs$secrets$runs_pvcs" ]; then
  # A volume whose reclaim policy is Retain outlives its claim; report it afterwards.
  for pvc in $pvcs; do
    retained="$retained$(retained_volume "$pvc")"
  done
  for pvc in $runs_pvcs; do
    retained_runs="$retained_runs$(retained_volume "$pvc")"
  done
  # All deletions are issued before waiting, so a slow claim never leaves the keys behind.
  for pvc in $pvcs $runs_pvcs; do
    k delete persistentvolumeclaim "$pvc" --wait=false >/dev/null
  done
  for secret in $secrets; do
    k delete secret "$secret" >/dev/null
    echo "Deleted Secret $secret (SESSION_SECRET, ENCRYPTION_KEY and the database password)."
  done
  for pvc in $pvcs; do
    if k wait --for=delete "persistentvolumeclaim/$pvc" --timeout 2m >/dev/null 2>&1; then
      echo "Deleted PersistentVolumeClaim $pvc (the bundled database)."
    else
      echo "PersistentVolumeClaim $pvc (the bundled database) is being deleted; a pod still uses it."
    fi
  done
  for pvc in $runs_pvcs; do
    if k wait --for=delete "persistentvolumeclaim/$pvc" --timeout 2m >/dev/null 2>&1; then
      echo "Deleted PersistentVolumeClaim $pvc (the Runs' results and spans)."
    else
      echo "PersistentVolumeClaim $pvc (the Runs' results and spans) is being deleted; a pod still uses it."
    fi
  done
  pvcs=
  secrets=
  runs_pvcs=
fi

echo
if [ -z "$pvcs$secrets$runs_pvcs$existing_claims$retained$retained_runs$external" ]; then
  echo "Nothing of release $release is left in namespace $ns."
  exit 0
fi

echo "Left in place:"
for secret in $secrets; do
  echo "  Secret $secret in namespace $ns: SESSION_SECRET, ENCRYPTION_KEY and the database password."
done
for pvc in $pvcs; do
  echo "  PersistentVolumeClaim $pvc in namespace $ns: the bundled database's data."
done
for pvc in $runs_pvcs; do
  echo "  PersistentVolumeClaim $pvc in namespace $ns: the Runs' results and spans."
done
for pvc in $existing_claims; do
  echo "  PersistentVolumeClaim $pvc in namespace $ns: the Runs' results and spans, given as runs.storage.existingClaim."
done
for pv in $retained; do
  echo "  PersistentVolume $pv: its reclaim policy is Retain, so it keeps the database's data."
done
for pv in $retained_runs; do
  echo "  PersistentVolume $pv: its reclaim policy is Retain, so it keeps the Runs' results and spans."
done
if [ -n "$external" ]; then
  echo "  External database $external: its tables and data are not touched."
fi

if [ -n "$pvcs$secrets$runs_pvcs" ]; then
  echo
  echo "Installing release $release again in namespace $ns reuses them."
  echo "To delete them, run the command below. It deletes the keys together with the bundled"
  if [ -n "$runs_pvcs" ]; then
    echo "database, because neither can be used without the other, and the Runs' results with"
    echo "them, because results whose database is gone belong to no Run:"
  else
    echo "database, because neither can be used without the other:"
  fi
  echo
  echo "  sh $0 --delete-data --namespace $ns $release"
fi
if [ -n "$existing_claims" ]; then
  echo
  echo "The script never deletes a claim given as runs.storage.existingClaim. Delete the Runs'"
  echo "results on it yourself if you no longer need them."
fi
if [ -n "$retained$retained_runs" ]; then
  echo
  echo "Delete the retained volume, and the data in its storage, with:"
  echo
  echo "  kubectl delete persistentvolume$retained$retained_runs"
fi
if [ -n "$external" ]; then
  echo
  if [ "$delete_data" = true ]; then
    echo "Values encrypted with the deleted ENCRYPTION_KEY, such as stored API keys, stay in the external database and can no longer be decrypted."
    echo "A new install on it starts with new keys: users sign in again and enter their API keys again."
  fi
  echo "Drop Agent Studio's tables in the external database yourself if you no longer need them."
fi
