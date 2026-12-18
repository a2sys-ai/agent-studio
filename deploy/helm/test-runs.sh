#!/bin/sh
# Installs the agent-studio chart with a runner image into a cluster and checks what the server
# and the runner may do there, that the results volume's claim outlives helm uninstall, and that
# turning Runs off again leaves the server on no deleted ServiceAccount.
# Pods do not need to start, so any cluster with RBAC works, even one without the server image.
# Needs helm and kubectl with a current context, and permission to impersonate ServiceAccounts.
# Deletes the namespace it creates.
# Run: sh deploy/helm/test-runs.sh [namespace]
set -eu

chart=$(cd "$(dirname "$0")/agent-studio" && pwd)
ns=${1:-agent-studio-runs-test}
release=runs
server_sa=$release-agent-studio-server
runner_sa=$release-agent-studio-runner
claim=$release-agent-studio-runs
failures=0

ok() { echo "ok: $1"; }
fail() {
  echo "FAIL: $1" >&2
  failures=$((failures + 1))
}

kubectl create namespace "$ns" >/dev/null
trap 'kubectl delete namespace "$ns" --wait=false >/dev/null 2>&1 || true' EXIT

helm install "$release" "$chart" --namespace "$ns" \
  --set runs.runnerImage=registry.example.com/harbor-runner:test >/dev/null

# can <ServiceAccount> <verb> <resource> [flags]: prints yes or no as the API server answers.
# kubectl exits 1 for no, so only its output counts.
can() {
  sa=$1
  shift
  # The flags last, so a --namespace among them wins over the release's.
  kubectl auth can-i --namespace "$ns" --as "system:serviceaccount:$ns:$sa" "$@" 2>/dev/null || true
}
# expect <answer> <ServiceAccount> <verb> <resource> [flags]
expect() {
  answer=$1
  shift
  got=$(can "$@")
  if [ "$got" = "$answer" ]; then
    ok "$1 can-i $2 $3 ${4:-}: $got"
  else
    fail "$1 can-i $2 $3 ${4:-}: '$got', expected $answer"
  fi
}

# The server creates and cancels runner Jobs and nothing outside its namespace.
expect yes "$server_sa" create jobs.batch
expect yes "$server_sa" delete jobs.batch
expect yes "$server_sa" get pods --subresource=log
expect yes "$server_sa" create secrets
expect no "$server_sa" create clusterroles
expect no "$server_sa" create pods
expect no "$server_sa" get secrets
expect no "$server_sa" create jobs.batch --namespace=default

# The runner opens task pods and runs commands in them, and starts no Jobs.
# `pods/exec` would be read as the pod named exec, so the subresource is asked for explicitly.
expect yes "$runner_sa" create pods --subresource=exec
expect yes "$runner_sa" create pods
expect yes "$runner_sa" create networkpolicies.networking.k8s.io
expect no "$runner_sa" create jobs.batch
expect no "$runner_sa" create secrets
expect no "$runner_sa" create clusterroles

kubectl --namespace "$ns" get persistentvolumeclaim "$claim" >/dev/null 2>&1 &&
  ok "the results claim $claim exists" || fail "the results claim $claim exists"

helm uninstall "$release" --namespace "$ns" >/dev/null
kubectl --namespace "$ns" get persistentvolumeclaim "$claim" >/dev/null 2>&1 &&
  ok "the results claim $claim stays after helm uninstall" ||
  fail "the results claim $claim stays after helm uninstall"
n=$(kubectl --namespace "$ns" get serviceaccounts,roles,rolebindings -l app.kubernetes.io/managed-by=Helm -o name | grep -c . || true)
[ "$n" -eq 0 ] && ok "helm uninstall removes the ServiceAccounts, Roles and RoleBindings" ||
  fail "$n ServiceAccounts, Roles or RoleBindings are left after helm uninstall"

# Turning Runs off again leaves the server on the namespace's default ServiceAccount, not on
# the deleted one, which would keep new server pods from being created.
helm install "$release" "$chart" --namespace "$ns" \
  --set runs.runnerImage=registry.example.com/harbor-runner:test >/dev/null
helm upgrade "$release" "$chart" --namespace "$ns" --set-string runs.runnerImage= >/dev/null
names=$(kubectl --namespace "$ns" get deployment "$release-agent-studio" \
  -o 'jsonpath={.spec.template.spec.serviceAccountName}/{.spec.template.spec.serviceAccount}')
if [ "$names" = / ] && ! kubectl --namespace "$ns" get serviceaccount "$server_sa" >/dev/null 2>&1; then
  ok "turning Runs off removes the server ServiceAccount and the Deployment no longer names it"
else
  fail "after turning Runs off the Deployment names ServiceAccount '$names'"
fi

if [ "$failures" -gt 0 ]; then
  echo "$failures check(s) failed" >&2
  exit 1
fi
echo "All Run permission checks passed."
