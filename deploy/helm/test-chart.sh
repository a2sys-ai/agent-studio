#!/bin/sh
# Renders the agent-studio chart with several values and checks the result.
# Needs helm and base64. Run from anywhere: sh deploy/helm/test-chart.sh
set -eu

chart=$(cd "$(dirname "$0")/agent-studio" && pwd)
failures=0

fail() {
  echo "FAIL: $*" >&2
  failures=$((failures + 1))
}

pass() {
  echo "ok: $*"
}

render() {
  helm template t "$chart" "$@"
}

# Prints the decoded value of a key in the chart's Secret.
secret_value() {
  key=$1
  shift
  render --show-only templates/secret.yaml "$@" |
    sed -n "s/^  $key: //p" | base64 -d
}

# A valid Fernet key: urlsafe base64 of 32 bytes.
fernet_key=$(head -c 32 /dev/urandom | base64 | tr '+/' '-_')
session_secret=0123456789abcdef0123456789abcdef-given

helm lint "$chart" >/dev/null && pass "helm lint" || fail "helm lint"

# Without values the chart generates keys in the formats the server checks at startup.
session=$(secret_value SESSION_SECRET)
[ "${#session}" -ge 32 ] && pass "generated SESSION_SECRET has ${#session} characters" ||
  fail "generated SESSION_SECRET is ${#session} characters"
key=$(secret_value ENCRYPTION_KEY)
if printf '%s' "$key" | grep -Eq '^[A-Za-z0-9_-]{43}=$' &&
  [ "$(printf '%s' "$key" | tr -- '-_' '+/' | base64 -d | wc -c)" -eq 32 ]; then
  pass "generated ENCRYPTION_KEY is a Fernet key"
else
  fail "generated ENCRYPTION_KEY is not a Fernet key: $key"
fi

# The bundled PostgreSQL 17 is created and the server points at it.
out=$(render)
printf '%s' "$out" | grep -q '^kind: StatefulSet' && pass "bundled PostgreSQL StatefulSet" ||
  fail "no PostgreSQL StatefulSet by default"
printf '%s' "$out" | grep -q 'image: "docker.io/library/postgres:17"' && pass "PostgreSQL 17" ||
  fail "PostgreSQL image is not 17"
# The startup probe gives PostgreSQL 10 minutes (60 x 10s) to start or replay WAL before
# the liveness probe, which has no initial delay, can restart it.
sts=$(printf '%s\n' "$out" | sed -n '/^kind: StatefulSet/,/^---/p')
probe=$(printf '%s\n' "$sts" | sed -n '/startupProbe:/,/failureThreshold:/p')
if printf '%s' "$probe" | grep -q 'periodSeconds: 10' &&
  printf '%s' "$probe" | grep -q 'failureThreshold: 60'; then
  pass "PostgreSQL startup probe allows 10 minutes"
else
  fail "PostgreSQL StatefulSet has no 10-minute startupProbe"
fi
printf '%s' "$out" | grep -q 'volumeClaimTemplates:' && pass "PostgreSQL data on a PVC" ||
  fail "PostgreSQL has no volumeClaimTemplates"
# One render, so the generated password in both keys is the same.
secret=$(render --show-only templates/secret.yaml)
url=$(printf '%s' "$secret" | sed -n 's/^  DATABASE_URL: //p' | base64 -d)
password=$(printf '%s' "$secret" | sed -n 's/^  POSTGRES_PASSWORD: //p' | base64 -d)
[ "$url" = "postgresql+asyncpg://studio:$password@t-agent-studio-postgresql:5432/studio" ] &&
  pass "DATABASE_URL points at the bundled PostgreSQL" || fail "DATABASE_URL is $url"
printf '%s' "$out" | grep -q 'command: \["alembic", "-c", "/app/backend/alembic.ini", "upgrade", "head"\]' &&
  pass "migration init container" || fail "no migration init container"

# Given keys are used as they are.
[ "$(secret_value SESSION_SECRET --set auth.sessionSecret=$session_secret)" = "$session_secret" ] &&
  pass "given SESSION_SECRET is used" || fail "given SESSION_SECRET is not used"
[ "$(secret_value ENCRYPTION_KEY --set auth.encryptionKey=$fernet_key)" = "$fernet_key" ] &&
  pass "given ENCRYPTION_KEY is used" || fail "given ENCRYPTION_KEY is not used"

# The server's Fernet also accepts standard base64; the chart stores the same key urlsafe.
standard_key=$(printf '%s' "$fernet_key" | tr -- '-_' '+/' | sed 's/^./+/; s/^\(.\)./\1\//')
[ "$(secret_value ENCRYPTION_KEY --set auth.encryptionKey=$standard_key)" = \
  "$(printf '%s' "$standard_key" | tr '+/' '-_')" ] &&
  pass "a standard base64 ENCRYPTION_KEY is stored urlsafe" ||
  fail "a standard base64 ENCRYPTION_KEY is not stored urlsafe"

# A long release name still gives the StatefulSet a name its pods can carry in a label,
# and the PostgreSQL Service a name of its own.
long=studio-for-the-research-team-with-a-long-name-0001
out=$(helm template $long "$chart")
sts=$(printf '%s' "$out" | sed -n '/^kind: StatefulSet/,/^spec:/s/^  name: //p')
server=$(printf '%s' "$out" | sed -n '/^kind: Deployment/,/^spec:/s/^  name: //p')
if [ "${#sts}" -le 52 ] && [ "$sts" != "$server" ]; then
  pass "StatefulSet name $sts fits in 52 characters"
else
  fail "StatefulSet name $sts (${#sts} characters, server $server)"
fi

# Values the server would refuse at startup fail the install instead.
expect_failure() {
  name=$1
  shift
  if render "$@" >/dev/null 2>&1; then
    fail "$name was accepted"
  else
    pass "$name is refused"
  fi
}
expect_failure "a 31-character auth.sessionSecret" --set auth.sessionSecret=0123456789012345678901234567890
expect_failure "a blank auth.sessionSecret" --set-string "auth.sessionSecret=$(printf '%40s' '')"
# 11 Hangul syllables are 33 bytes but 11 characters; the server counts characters.
expect_failure "an 11-character multibyte auth.sessionSecret" \
  --set-string "auth.sessionSecret=가나다라마바사아자차카"
expect_failure "a non-Fernet auth.encryptionKey" --set auth.encryptionKey=not-a-key
expect_failure "env=local" --set env=local
expect_failure "env=demo" --set env=demo
expect_failure "google.allowedEmailDomain with @" --set google.allowedEmailDomain=@example.com
expect_failure "an uppercase google.allowedEmailDomain" --set google.allowedEmailDomain=Example.com
expect_failure "google.allowedEmailDomain with a trailing dot" --set google.allowedEmailDomain=example.com.
expect_failure "google.clientId without google.clientSecret" --set google.clientId=cid
expect_failure "google.clientSecret without google.clientId" --set google.clientSecret=csecret
expect_failure "google.clientId with a blank google.clientSecret" \
  --set google.clientId=cid --set-string "google.clientSecret=   "
render --set-string "google.clientId=   " >/dev/null 2>&1 &&
  pass "a blank google.clientId alone leaves Google sign-in off" ||
  fail "a blank google.clientId alone is refused"
expect_failure "a postgresql:// externalDatabase.url" \
  --set externalDatabase.url=postgresql://u:p@db:5432/studio
expect_failure "a postgresql.auth.password with @" --set 'postgresql.auth.password=p@ss'
expect_failure "a postgresql.auth.username with @" --set 'postgresql.auth.username=dev@team'
expect_failure "a postgresql.auth.database with /" --set 'postgresql.auth.database=a/b'

# A tag that is not a string is refused: printing it as a string would point at another
# image, such as 1.1 for an unquoted 1.10 in a values file.
values_dir=$(mktemp -d)
trap 'rm -rf "$values_dir"' EXIT
# Writes a values file with the given image.tag line and prints its path.
tag_values() {
  file="$values_dir/$1.yaml"
  printf 'image:\n  tag: %s\n' "$2" >"$file"
  printf '%s' "$file"
}
if out=$(render --set image.tag=1567 2>&1); then
  fail "a numeric image.tag from --set was accepted"
elif printf '%s' "$out" | grep -q 'image\.tag' && printf '%s' "$out" | grep -q -- '--set-string'; then
  pass "a numeric image.tag from --set is refused with a hint to use --set-string"
else
  fail "a numeric image.tag from --set is refused without naming image.tag and --set-string: $out"
fi
expect_failure "a boolean image.tag" --set image.tag=true
expect_failure "an unquoted date image.tag in a values file" -f "$(tag_values date 20261218)"
expect_failure "an unquoted version image.tag in a values file" -f "$(tag_values version 1.10)"
expect_failure "an unquoted 0 image.tag in a values file" -f "$(tag_values zero 0)"

# Prints the server and migration image lines, which come from the agent-studio.image helper.
server_images() {
  render --show-only templates/deployment.yaml "$@" | sed -n 's/^ *image: \(agent-studio:.*\)$/\1/p'
}
expect_images() {
  want=$1
  name=$2
  shift 2
  got=$(server_images "$@" 2>&1) || true
  if [ "$(printf '%s\n' "$got" | grep -c -x "$want")" -eq 2 ] && [ "$(printf '%s\n' "$got" | wc -l)" -eq 2 ]; then
    pass "$name gives the server and the migration $want"
  else
    fail "$name does not give the server and the migration $want: $got"
  fi
}
expect_images agent-studio:1567 "--set-string image.tag=1567" --set-string image.tag=1567
expect_images agent-studio:1.10 'a quoted "1.10" image.tag in a values file' -f "$(tag_values quoted '"1.10"')"
expect_images agent-studio:0.1.0 "no image.tag"
expect_images agent-studio:0.1.0 "an empty image.tag" --set-string image.tag=
expect_images agent-studio:0.1.0 "a null image.tag" --set image.tag=null

# An external database replaces the bundled PostgreSQL.
external=postgresql+asyncpg://studio:secret@db.example.com:5432/studio
out=$(render --set externalDatabase.url=$external)
if printf '%s' "$out" | grep -q -e '^kind: StatefulSet' -e 'wait-for-postgresql' -e 'POSTGRES_PASSWORD'; then
  fail "external database still renders the bundled PostgreSQL"
else
  pass "external database renders no bundled PostgreSQL"
fi
[ "$(secret_value DATABASE_URL --set externalDatabase.url=$external)" = "$external" ] &&
  pass "DATABASE_URL is the external database" || fail "DATABASE_URL is not the external database"

# Google sign-in and the public URL come from the values file.
out=$(render --set publicBaseUrl=https://studio.example.com --set google.clientId=cid \
  --set google.clientSecret=csecret --set google.allowedEmailDomain=example.com)
printf '%s' "$out" | grep -A1 'name: PUBLIC_BASE_URL' | grep -q '"https://studio.example.com"' &&
  pass "PUBLIC_BASE_URL from values" || fail "PUBLIC_BASE_URL not from values"
printf '%s' "$out" | grep -A1 'name: GOOGLE_CLIENT_ID' | grep -q '"cid"' &&
  pass "GOOGLE_CLIENT_ID from values" || fail "GOOGLE_CLIENT_ID not from values"
printf '%s' "$out" | grep -A1 'name: ALLOWED_EMAIL_DOMAIN' | grep -q '"example.com"' &&
  pass "ALLOWED_EMAIL_DOMAIN from values" || fail "ALLOWED_EMAIL_DOMAIN not from values"

# The server keeps its own ISSUE_REPORT_URL default unless the values name one. "" is passed on,
# because it hides Report an issue.
render | grep -q 'name: ISSUE_REPORT_URL' &&
  fail "ISSUE_REPORT_URL is set by default" || pass "ISSUE_REPORT_URL is not set by default"
render --set issueReportUrl=https://support.example.com/new | grep -A1 'name: ISSUE_REPORT_URL' | grep -q '"https://support.example.com/new"' &&
  pass "ISSUE_REPORT_URL from values" || fail "ISSUE_REPORT_URL not from values"
render --set issueReportUrl= | grep -A1 'name: ISSUE_REPORT_URL' | grep -q 'value: ""' &&
  pass "an empty ISSUE_REPORT_URL from values" || fail "an empty ISSUE_REPORT_URL not from values"

# The private host list reaches the server as one value, commas included, and only when set.
out=$(render --set-string 'allowedPrivateLlmHosts=gw.internal\,10.0.0.0/24')
printf '%s' "$out" | grep -A1 'name: ALLOWED_PRIVATE_LLM_HOSTS' | grep -q '"gw.internal,10.0.0.0/24"' &&
  pass "ALLOWED_PRIVATE_LLM_HOSTS from values" || fail "ALLOWED_PRIVATE_LLM_HOSTS not from values"
out=$(render)
printf '%s' "$out" | grep -q 'name: ALLOWED_PRIVATE_LLM_HOSTS' &&
  fail "ALLOWED_PRIVATE_LLM_HOSTS set without a value" || pass "no ALLOWED_PRIVATE_LLM_HOSTS without a value"
[ "$(secret_value GOOGLE_CLIENT_SECRET --set google.clientId=cid --set google.clientSecret=csecret)" = csecret ] &&
  pass "GOOGLE_CLIENT_SECRET from values" || fail "GOOGLE_CLIENT_SECRET not from values"

# The GitHub token goes into a Secret of its own, never as plain text into the pod spec,
# and only when it is given.
github_token=ghp_test0123456789
github_secret() {
  render --show-only templates/github-secret.yaml "$@"
}
[ "$(github_secret --set github.token=$github_token | grep -c '^  GITHUB_TOKEN: ')" -eq 1 ] &&
  pass "given github.token is one GITHUB_TOKEN key in a Secret" ||
  fail "given github.token is not one GITHUB_TOKEN key in a Secret"
[ "$(github_secret --set github.token=$github_token | sed -n 's/^  GITHUB_TOKEN: //p' | base64 -d)" = \
  "$github_token" ] && pass "GITHUB_TOKEN from values" || fail "GITHUB_TOKEN not from values"
[ "$(github_secret --set-string "github.token=  $github_token " |
  sed -n 's/^  GITHUB_TOKEN: //p' | base64 -d)" = "$github_token" ] &&
  pass "GITHUB_TOKEN is stored without surrounding whitespace" ||
  fail "GITHUB_TOKEN keeps surrounding whitespace"
# The kept Secret survives helm uninstall and a reinstall adopts it without deleting keys,
# so the token must never be in it.
if render --show-only templates/secret.yaml --set github.token=$github_token | grep -q GITHUB_TOKEN; then
  fail "the kept Secret holds GITHUB_TOKEN"
else
  pass "the kept Secret holds no GITHUB_TOKEN"
fi
github_secret --set github.token=$github_token | grep -q 'helm.sh/resource-policy' &&
  fail "the GitHub token Secret outlives helm uninstall" ||
  pass "the GitHub token Secret has no keep policy"
deployment=$(render --show-only templates/deployment.yaml --set github.token=$github_token)
if printf '%s' "$deployment" | grep -q -e 'GITHUB_TOKEN' -e "$github_token"; then
  fail "the Deployment carries the GitHub token"
else
  pass "the Deployment carries no GitHub token"
fi
[ "$(printf '%s' "$deployment" | grep -A1 'name: t-agent-studio-github$' | grep -c 'optional: true')" -eq 2 ] &&
  pass "the server and the migration read the GitHub token Secret" ||
  fail "the server or the migration does not read the GitHub token Secret"
# Values without a github key, as `helm upgrade --reuse-values` gives a release installed
# before the key existed, render like an empty token.
if out=$(render --set github=null 2>&1) && ! printf '%s' "$out" | grep -q GITHUB_TOKEN; then
  pass "values without a github key render without a GitHub token"
else
  fail "values without a github key: $(printf '%s' "$out" | tail -1)"
fi
for args in "" "--set-string github.token=" "--set-string github.token=   "; do
  # shellcheck disable=SC2086 # args holds zero or two words
  if render $args | grep -q -e 'GITHUB_TOKEN' -e 'agent-studio-github'; then
    fail "GitHub token Secret rendered without a token (${args:-no values})"
  else
    pass "no GitHub token Secret without a token (${args:-no values})"
  fi
done

# A replaced token changes the pod template, so the server restarts and reads it.
checksum() {
  render --show-only templates/deployment.yaml "$@" | sed -n 's/^ *checksum\/secret: //p'
}
first=$(checksum --set github.token=ghp_first)
second=$(checksum --set github.token=ghp_second)
none=$(checksum)
if [ -n "$first" ] && [ "$first" != "$second" ] && [ "$first" != "$none" ]; then
  pass "checksum/secret changes with github.token"
else
  fail "checksum/secret does not change with github.token ($first, $second, $none)"
fi

admin_password=correct-horse-battery
admin_secret() {
  render --show-only templates/initial-admin-secret.yaml "$@"
}
[ "$(admin_secret --set initialAdmin.email=a@example.com --set initialAdmin.password=$admin_password |
  sed -n 's/^  INITIAL_ADMIN_PASSWORD: //p' | base64 -d)" = "$admin_password" ] &&
  pass "initialAdmin.password is INITIAL_ADMIN_PASSWORD in a Secret" ||
  fail "initialAdmin.password is not INITIAL_ADMIN_PASSWORD in a Secret"
if render --show-only templates/secret.yaml --set initialAdmin.email=a@example.com \
  --set initialAdmin.password=$admin_password | grep -q INITIAL_ADMIN; then
  fail "the kept Secret holds INITIAL_ADMIN_PASSWORD"
else
  pass "the kept Secret holds no INITIAL_ADMIN_PASSWORD"
fi
admin_secret --set initialAdmin.email=a@example.com --set initialAdmin.password=$admin_password |
  grep -q 'helm.sh/resource-policy' &&
  fail "the first admin Secret outlives helm uninstall" ||
  pass "the first admin Secret has no keep policy"
deployment=$(render --show-only templates/deployment.yaml --set initialAdmin.email=a@example.com \
  --set initialAdmin.password=$admin_password)
if printf '%s' "$deployment" | grep -q -e 'INITIAL_ADMIN_PASSWORD' -e "$admin_password"; then
  fail "the Deployment carries the first admin password"
else
  pass "the Deployment carries no first admin password"
fi
printf '%s' "$deployment" | grep -A1 'name: INITIAL_ADMIN_EMAIL' | grep -q '"a@example.com"' &&
  pass "INITIAL_ADMIN_EMAIL from values" || fail "INITIAL_ADMIN_EMAIL not from values"
[ "$(printf '%s' "$deployment" | grep -A1 'name: t-agent-studio-initial-admin$' | grep -c 'optional: true')" -eq 2 ] &&
  pass "the server and the migration read the first admin Secret" ||
  fail "the server or the migration does not read the first admin Secret"
for args in "" "--set initialAdmin=null"; do
  # shellcheck disable=SC2086 # args holds zero or two words
  if out=$(render $args 2>&1) && ! printf '%s' "$out" | grep -q 'INITIAL_ADMIN'; then
    pass "no first admin without values (${args:-no values})"
  else
    fail "first admin rendered or render failed without values (${args:-no values}): $(printf '%s' "$out" | tail -1)"
  fi
done
for args in "--set initialAdmin.email=a@example.com" "--set initialAdmin.password=$admin_password"; do
  # shellcheck disable=SC2086 # args holds two words
  if render $args >/dev/null 2>&1; then
    fail "the chart renders with only one of the first admin values ($args)"
  else
    pass "the chart refuses only one of the first admin values ($args)"
  fi
done

first=$(checksum --set auth.sessionSecret=$session_secret --set initialAdmin.email=a@example.com --set initialAdmin.password=first-password-12)
second=$(checksum --set auth.sessionSecret=$session_secret --set initialAdmin.email=a@example.com --set initialAdmin.password=second-password-12)
none=$(checksum --set auth.sessionSecret=$session_secret)
if [ -n "$first" ] && [ "$first" != "$second" ] && [ "$first" != "$none" ]; then
  pass "checksum/secret changes with initialAdmin.password"
else
  fail "checksum/secret does not change with initialAdmin.password ($first, $second, $none)"
fi

# Runs are on only with a runner image. Without one the chart creates nothing for them and
# the server pod carries no API token.
# doc <kind> <name>: one document of the render in $out, from its kind line to the next ---.
doc() {
  printf '%s\n' "$out" | awk -v kind="kind: $1" -v name="  name: $2" '
    /^---/ { if (found) exit; inside = 0; buf = ""; next }
    $0 == kind { inside = 1 }
    { buf = buf $0 "\n" }
    inside && $0 == name { found = 1 }
    END { if (found) printf "%s", buf }'
}
# count_kind <kind>: how many documents of that kind the render in $out holds.
count_kind() {
  printf '%s\n' "$out" | grep -c "^kind: $1\$" || true
}
# env_value <name>: the value of the first env entry with that name in $out, unquoted.
env_value() {
  printf '%s\n' "$out" | sed -n "/^ *- name: $1\$/{n;s/^ *value: //p;}" | head -1 | sed 's/^"\(.*\)"$/\1/'
}
# rules <role>: the Role's rules, without comments.
rules() {
  doc Role "$1" | sed -n '/^rules:/,$p' | grep -v '^ *#'
}

for args in "" "--set-string runs.runnerImage=" "--set-string runs.runnerImage=   " "--set runs=null"; do
  # shellcheck disable=SC2086 # args holds zero or two words
  out=$(render $args)
  label=${args:-no values}
  n=$(($(count_kind ServiceAccount) + $(count_kind Role) + $(count_kind RoleBinding) + $(count_kind ClusterRole)))
  [ "$n" -eq 0 ] && pass "no ServiceAccount, Role or RoleBinding without a runner image ($label)" ||
    fail "$n ServiceAccount, Role or RoleBinding documents without a runner image ($label)"
  [ "$(count_kind PersistentVolumeClaim)" -eq 0 ] &&
    pass "no results PersistentVolumeClaim without a runner image ($label)" ||
    fail "a PersistentVolumeClaim without a runner image ($label)"
  deployment=$(doc Deployment t-agent-studio)
  if printf '%s\n' "$deployment" | grep -q '^      automountServiceAccountToken: false$' &&
    ! printf '%s\n' "$deployment" | grep -q -e 'serviceAccountName' -e 'HARBOR_' -e 'K8S_'; then
    pass "the server pod mounts no API token and has no Run settings ($label)"
  else
    fail "the server pod mounts an API token or has Run settings ($label)"
  fi
done

runner_image=registry.example.com/harbor-runner:0.1.0-kubernetes
ns=studio-team
out=$(render --namespace $ns --set runs.runnerImage=$runner_image)
for name in HARBOR_ENVIRONMENT HARBOR_JOB_IMAGE K8S_JOB_SERVICE_ACCOUNT K8S_NAMESPACE HARBOR_TASK_NAMESPACE \
  HARBOR_AGENT HARBOR_RESULTS_URI AGENT_TRACE_URI K8S_JOB_STORAGE_CLAIM K8S_JOB_STORAGE_MOUNT_PATH; do
  # The server and the migration read the same settings.
  n=$(printf '%s\n' "$out" | grep -c "^ *- name: $name\$" || true)
  [ "$n" -eq 2 ] && pass "$name is set for the server and the migration" ||
    fail "$name is set $n times, expected 2"
done
[ "$(env_value HARBOR_ENVIRONMENT)" = kubernetes ] && pass "HARBOR_ENVIRONMENT is kubernetes" ||
  fail "HARBOR_ENVIRONMENT is $(env_value HARBOR_ENVIRONMENT)"
[ "$(env_value HARBOR_JOB_IMAGE)" = "$runner_image" ] && pass "HARBOR_JOB_IMAGE is runs.runnerImage" ||
  fail "HARBOR_JOB_IMAGE is $(env_value HARBOR_JOB_IMAGE)"
[ "$(env_value HARBOR_AGENT)" = agents.terminus_2_agent:Terminus2Agent ] && pass "HARBOR_AGENT is set" ||
  fail "HARBOR_AGENT is $(env_value HARBOR_AGENT)"
for name in K8S_NAMESPACE HARBOR_TASK_NAMESPACE; do
  [ "$(env_value $name)" = $ns ] && pass "$name is the release namespace" ||
    fail "$name is $(env_value $name), not the release namespace $ns"
done

# The server runs as the ServiceAccount its Role is bound to, with the token mounted.
deployment=$(doc Deployment t-agent-studio)
server_sa=$(printf '%s\n' "$deployment" | sed -n 's/^      serviceAccountName: //p')
# bound <role>: the ServiceAccount the RoleBinding of that Role names, if it is in this namespace.
bound() {
  printf '%s\n' "$out" | awk -v role="  name: $1" -v ns="    namespace: $ns" '
    /^---/ { binding = 0; ref = 0; matched = 0; sa = ""; next }
    /^kind: RoleBinding$/ { binding = 1 }
    binding && /^roleRef:/ { ref = 1 }
    binding && ref && $0 == role { matched = 1 }
    binding && matched && /^    name: / { sa = $2 }
    binding && matched && sa != "" && $0 == ns { print sa; exit }'
}
server_role=t-agent-studio-server
runner_role=t-agent-studio-runner
[ -n "$server_sa" ] && [ "$server_sa" = "$(bound $server_role)" ] &&
  [ "$(count_kind ServiceAccount)" -eq 2 ] &&
  printf '%s\n' "$out" | grep -q "^  name: $server_sa\$" &&
  pass "the server runs as $server_sa, bound to Role $server_role" ||
  fail "the server's serviceAccountName ($server_sa) is not the ServiceAccount bound to Role $server_role ($(bound $server_role))"
if printf '%s\n' "$deployment" | grep -q 'automountServiceAccountToken: false'; then
  fail "the server pod does not mount its API token"
else
  pass "the server pod mounts its API token"
fi
runner_sa=$(env_value K8S_JOB_SERVICE_ACCOUNT)
[ -n "$runner_sa" ] && [ "$runner_sa" = "$(bound $runner_role)" ] && [ "$runner_sa" != "$server_sa" ] &&
  pass "K8S_JOB_SERVICE_ACCOUNT $runner_sa is bound to Role $runner_role" ||
  fail "K8S_JOB_SERVICE_ACCOUNT ($runner_sa) is not the ServiceAccount bound to Role $runner_role ($(bound $runner_role))"
[ "$(count_kind ClusterRole)$(count_kind ClusterRoleBinding)" = 00 ] && pass "no cluster-wide RBAC" ||
  fail "the chart renders a ClusterRole or ClusterRoleBinding"

expected_server_rules='rules:
  - apiGroups: ["batch"]
    resources: ["jobs"]
    verbs: ["create", "get", "delete"]
  - apiGroups: [""]
    resources: ["pods"]
    verbs: ["list"]
  - apiGroups: [""]
    resources: ["pods/log"]
    verbs: ["get"]
  - apiGroups: [""]
    resources: ["secrets"]
    verbs: ["create", "patch", "delete"]'
expected_runner_rules='rules:
  - apiGroups: [""]
    resources: ["pods"]
    verbs: ["create", "get", "delete"]
  - apiGroups: [""]
    resources: ["pods/exec"]
    verbs: ["create", "get"]
  - apiGroups: ["networking.k8s.io"]
    resources: ["networkpolicies"]
    verbs: ["create", "patch", "delete"]'
[ "$(rules $server_role)" = "$expected_server_rules" ] &&
  pass "the server Role holds only jobs, pods, pods/log and secrets with the listed verbs" ||
  fail "the server Role's rules differ: $(rules $server_role)"
[ "$(rules $runner_role)" = "$expected_runner_rules" ] &&
  pass "the runner Role holds only pods, pods/exec and networkpolicies with the listed verbs" ||
  fail "the runner Role's rules differ: $(rules $runner_role)"

# Results and spans lie under the path where the server mounts the claim the runners get.
mount_path=$(env_value K8S_JOB_STORAGE_MOUNT_PATH)
claim=$(env_value K8S_JOB_STORAGE_CLAIM)
for name in HARBOR_RESULTS_URI AGENT_TRACE_URI; do
  case $(env_value $name) in
    "file://$mount_path/"?*) pass "$name $(env_value $name) is under $mount_path" ;;
    *) fail "$name $(env_value $name) is not under K8S_JOB_STORAGE_MOUNT_PATH $mount_path" ;;
  esac
done
[ "$(env_value HARBOR_RESULTS_URI)" != "$(env_value AGENT_TRACE_URI)" ] &&
  pass "results and spans are separate directories" || fail "results and spans share a directory"
volume=$(printf '%s\n' "$deployment" | awk -v claim="            claimName: $claim" '
  /^        - name: / { name = $3 } $0 == claim { print name; exit }')
mounted_at=$(printf '%s\n' "$deployment" | sed -n '/^          volumeMounts:/,$p' |
  sed -n "/^            - name: $volume\$/{n;s/^ *mountPath: //p;}" | head -1 | tr -d '"')
[ -n "$claim" ] && [ -n "$volume" ] && [ "$mounted_at" = "$mount_path" ] &&
  pass "the server mounts claim $claim at $mount_path" ||
  fail "the server does not mount claim $claim at $mount_path (volume '$volume' at '$mounted_at')"
pvc=$(doc PersistentVolumeClaim "$claim")
[ "$(count_kind PersistentVolumeClaim)" -eq 1 ] && [ -n "$pvc" ] &&
  pass "the chart creates the results claim $claim" || fail "the chart does not create one claim $claim"
printf '%s\n' "$pvc" | grep -q 'helm.sh/resource-policy: keep' &&
  pass "the results claim outlives helm uninstall" || fail "the results claim has no keep policy"

out=$(render --set runs.runnerImage=$runner_image --set runs.storage.size=50Gi \
  --set runs.storage.storageClass=nfs --set 'runs.storage.accessModes={ReadWriteMany}' \
  --set runs.storage.mountPath=/srv/runs/)
pvc=$(doc PersistentVolumeClaim t-agent-studio-runs)
if printf '%s\n' "$pvc" | grep -q 'storage: "50Gi"' && printf '%s\n' "$pvc" | grep -q 'storageClassName: "nfs"' &&
  printf '%s\n' "$pvc" | grep -q -- '- ReadWriteMany'; then
  pass "the results claim's size, storage class and access modes come from the values"
else
  fail "the results claim's size, storage class or access modes do not come from the values"
fi
[ "$(env_value K8S_JOB_STORAGE_MOUNT_PATH)" = /srv/runs ] &&
  [ "$(env_value HARBOR_RESULTS_URI)" = file:///srv/runs/results ] &&
  pass "a trailing slash on runs.storage.mountPath is dropped" ||
  fail "runs.storage.mountPath /srv/runs/ gives $(env_value K8S_JOB_STORAGE_MOUNT_PATH) and $(env_value HARBOR_RESULTS_URI)"

# A runner image from a private registry is pulled with the server's pull secrets.
out=$(render --set runs.runnerImage=$runner_image --set 'imagePullSecrets[0].name=registry-login')
doc ServiceAccount t-agent-studio-runner | grep -q -- '- name: registry-login' &&
  pass "the runner ServiceAccount carries imagePullSecrets" ||
  fail "the runner ServiceAccount carries no imagePullSecrets"

# `helm upgrade --reuse-values --set runs.runnerImage=...` on a release that predates the
# storage values renders with the chart's defaults.
out=$(render --set runs.runnerImage=$runner_image --set runs.storage=null)
pvc=$(doc PersistentVolumeClaim t-agent-studio-runs)
if [ "$(env_value K8S_JOB_STORAGE_MOUNT_PATH)" = /var/lib/agent-studio/runs ] &&
  printf '%s\n' "$pvc" | grep -q 'storage: "20Gi"' && printf '%s\n' "$pvc" | grep -q -- '- ReadWriteOnce'; then
  pass "values without runs.storage render with the default results volume"
else
  fail "values without runs.storage do not render the default results volume"
fi

# An existing claim is used as it is.
out=$(render --set runs.runnerImage=$runner_image --set runs.storage.existingClaim=shared-results)
[ "$(count_kind PersistentVolumeClaim)" -eq 0 ] && pass "an existing claim means no results claim of the chart" ||
  fail "the chart creates a results claim although runs.storage.existingClaim is set"
[ "$(env_value K8S_JOB_STORAGE_CLAIM)" = shared-results ] && pass "K8S_JOB_STORAGE_CLAIM is the existing claim" ||
  fail "K8S_JOB_STORAGE_CLAIM is $(env_value K8S_JOB_STORAGE_CLAIM)"
doc Deployment t-agent-studio | grep -q '^            claimName: shared-results$' &&
  pass "the server mounts the existing claim" || fail "the server does not mount the existing claim"

# The server refuses to start unless the mount path is absolute.
expect_failure "a relative runs.storage.mountPath" --set runs.runnerImage=$runner_image --set runs.storage.mountPath=runs
expect_failure "runs.storage.mountPath /" --set runs.runnerImage=$runner_image --set runs.storage.mountPath=/
out=$(render --set runs.runnerImage=$runner_image --set-string runs.storage.mountPath=)
[ "$(env_value K8S_JOB_STORAGE_MOUNT_PATH)" = /var/lib/agent-studio/runs ] &&
  pass "an empty runs.storage.mountPath means the default" ||
  fail "an empty runs.storage.mountPath gives $(env_value K8S_JOB_STORAGE_MOUNT_PATH)"

# A long release name still gives every Run object a valid name of at most 63 characters.
out=$(helm template $long "$chart" --set runs.runnerImage=$runner_image)
names=$(printf '%s\n' "$out" | sed -n '/^kind: \(ServiceAccount\|Role\|RoleBinding\|PersistentVolumeClaim\)$/,/^  name: /s/^  name: //p')
too_long=$(printf '%s\n' "$names" | awk 'length($0) > 63 || $0 !~ /^[a-z0-9]([-a-z0-9]*[a-z0-9])?$/')
[ "$(printf '%s\n' "$names" | sort -u | wc -l)" -eq 3 ] && [ -z "$too_long" ] &&
  pass "Run object names fit with a long release name" || fail "Run object names: $names"

if [ "$failures" -gt 0 ]; then
  echo "$failures check(s) failed" >&2
  exit 1
fi
echo "All chart checks passed."
