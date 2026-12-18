#!/bin/sh
# Installs the agent-studio chart into a cluster and checks that the generated keys and the
# database password survive helm upgrade, rollout restart, switching to an external
# database and back, and uninstall followed by install, and that a GitHub token removed
# from the values, or by helm uninstall, leaves the cluster.
# Pods do not need to start, so any cluster works, even one without the server image.
# Needs helm and kubectl with a current context. Deletes the namespace it creates.
# Run: sh deploy/helm/test-chart-upgrade.sh [namespace]
set -eu

chart=$(cd "$(dirname "$0")/agent-studio" && pwd)
ns=${1:-agent-studio-chart-test}
release=keys
secret=$release-agent-studio
external=postgresql+asyncpg://studio:pw@db.example.com:5432/studio
failures=0

kubectl create namespace "$ns" >/dev/null
trap 'kubectl delete namespace "$ns" --wait=false >/dev/null 2>&1 || true' EXIT

# Prints a hash of each kept value, never the value itself.
hashes() {
  for key in SESSION_SECRET ENCRYPTION_KEY POSTGRES_PASSWORD; do
    value=$(kubectl -n "$ns" get secret "$secret" -o "jsonpath={.data.$key}")
    printf '%s %s\n' "$key" "$(printf '%s' "$value" | base64 -d | sha256sum | cut -c1-16)"
  done
}

check_same() {
  now=$(hashes)
  if [ "$now" = "$installed" ]; then
    echo "ok: keys unchanged after $1"
  else
    echo "FAIL: keys changed after $1" >&2
    printf 'installed:\n%s\nnow:\n%s\n' "$installed" "$now" >&2
    failures=$((failures + 1))
  fi
}

notes=$(helm install "$release" "$chart" -n "$ns" \
  --set google.clientId=cid --set google.clientSecret=csecret)
installed=$(hashes)
if [ "$(printf '%s\n' "$notes" | grep -c 'github.token is empty')" -eq 1 ]; then
  echo "ok: NOTES recommend a GitHub token once"
else
  echo "FAIL: NOTES do not recommend a GitHub token exactly once" >&2
  failures=$((failures + 1))
fi
# helm template does not render NOTES.txt; install and upgrade print it.
if printf '%s' "$notes" | grep -q 'WARNING: google.allowedEmailDomain is empty'; then
  echo "ok: NOTES warn that every Google account can sign in"
else
  echo "FAIL: NOTES do not warn about an empty google.allowedEmailDomain" >&2
  failures=$((failures + 1))
fi
echo "after install:"
echo "$installed"

notes=$(helm upgrade "$release" "$chart" -n "$ns" --set logLevel=DEBUG \
  --set google.clientId=cid --set google.clientSecret=csecret --set google.allowedEmailDomain=example.com)
if printf '%s' "$notes" | grep -q 'allowedEmailDomain is empty'; then
  echo "FAIL: NOTES warn about google.allowedEmailDomain although it is set" >&2
  failures=$((failures + 1))
else
  echo "ok: NOTES do not warn once google.allowedEmailDomain is set"
fi
check_same "helm upgrade"

# A restart writes nothing to the Secret, and new pods read the keys from it. This guards
# against a chart change that ties the Secret to the pod template.
kubectl -n "$ns" rollout restart "deployment/$secret" >/dev/null
check_same "kubectl rollout restart"

helm upgrade "$release" "$chart" -n "$ns" --set externalDatabase.url=$external >/dev/null
notes=$(helm upgrade "$release" "$chart" -n "$ns")
if printf '%s' "$notes" | grep -q 'allowedEmailDomain is empty'; then
  echo "FAIL: NOTES warn about google.allowedEmailDomain although Google sign-in is off" >&2
  failures=$((failures + 1))
else
  echo "ok: NOTES do not warn about google.allowedEmailDomain while Google sign-in is off"
fi
check_same "switching to an external database and back"

helm uninstall "$release" -n "$ns" >/dev/null
kubectl -n "$ns" get secret "$secret" >/dev/null && echo "ok: Secret kept after helm uninstall"
helm install "$release" "$chart" -n "$ns" >/dev/null
check_same "helm uninstall and install"

# A GitHub token removed from the values must leave the cluster, and the server must restart
# to drop it, or a revoked token stays in use. A release of its own, installed with a token.
token_release=token
github_secret=$token_release-agent-studio-github
# Prints how many GITHUB_TOKEN keys the release's Secrets hold.
github_keys() {
  for name in "$token_release-agent-studio" "$github_secret"; do
    kubectl -n "$ns" get secret "$name" --ignore-not-found \
      -o go-template='{{range $k, $v := .data}}{{$k}}{{"\n"}}{{end}}'
  done | grep -c '^GITHUB_TOKEN$' || true
}
expect_keys() {
  if [ "$(github_keys)" -eq "$1" ]; then
    echo "ok: $1 GITHUB_TOKEN key(s) after $2"
  else
    echo "FAIL: $(github_keys) GITHUB_TOKEN key(s) after $2, expected $1" >&2
    failures=$((failures + 1))
  fi
}
pod_checksum() {
  kubectl -n "$ns" get deployment "$token_release-agent-studio" \
    -o "jsonpath={.spec.template.metadata.annotations.checksum/secret}"
}
# Like a values file the token line was deleted from. A helm upgrade given no values at all
# reuses the last release's values, token included.
values=$(mktemp)
trap 'rm -f "$values"; kubectl delete namespace "$ns" --wait=false >/dev/null 2>&1 || true' EXIT
printf 'logLevel: INFO\n' >"$values"

notes=$(helm install "$token_release" "$chart" -n "$ns" --set github.token=ghp_test0123456789)
if printf '%s' "$notes" | grep -q 'github.token is empty'; then
  echo "FAIL: NOTES recommend a GitHub token although it is set" >&2
  failures=$((failures + 1))
else
  echo "ok: NOTES do not recommend a GitHub token once it is set"
fi
expect_keys 1 "install with github.token"
with_token=$(pod_checksum)
helm upgrade "$token_release" "$chart" -n "$ns" --values "$values" >/dev/null
expect_keys 0 "helm upgrade without github.token"
if [ -n "$with_token" ] && [ "$(pod_checksum)" != "$with_token" ]; then
  echo "ok: the server pod template changes when github.token is removed"
else
  echo "FAIL: the server pod template stays the same when github.token is removed" >&2
  failures=$((failures + 1))
fi

helm upgrade "$token_release" "$chart" -n "$ns" --set github.token=ghp_test0123456789 >/dev/null
expect_keys 1 "helm upgrade with github.token again"
helm uninstall "$token_release" -n "$ns" >/dev/null
expect_keys 0 "helm uninstall"
helm install "$token_release" "$chart" -n "$ns" --values "$values" >/dev/null
expect_keys 0 "helm install without github.token over the kept Secret"

if [ "$failures" -gt 0 ]; then
  echo "$failures check(s) failed" >&2
  exit 1
fi
echo "All upgrade checks passed."
