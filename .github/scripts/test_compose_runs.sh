#!/bin/sh
# Installs Agent Studio with deploy/compose and STUDIO_RUNS=k3s on this machine's Docker engine
# and checks what a Run needs: k3s holds the runner's ServiceAccount, Role and a Bound results
# claim, the runner may exec into pods but not create Jobs, the server reaches the k3s API with
# its own ServiceAccount token, not an admin certificate, and reads what a k3s pod wrote to the claim, the results volume survives `down`, and the next `up`
# prepares everything again, the runner image of the last build included. A runner pod builds a task
# image with BuildKit and pushes it to the registry k3s pulls from; other pods reach neither.
# STUDIO_TASK_BUILDS=off takes the builder and registry out of k3s and the server.
# Removes its containers, volumes and test image when it ends.
# Needs a Docker engine with Compose, and python3. Run: sh .github/scripts/test_compose_runs.sh
set -eu
file=$(cd "$(dirname "$0")/../../deploy/compose" && pwd)/compose.yaml
project=studio-compose-runs-test
port=18020

# Only these settings, not a deploy/compose/.env someone keeps locally.
unset DATABASE_URL SESSION_SECRET ENCRYPTION_KEY GOOGLE_CLIENT_ID GOOGLE_CLIENT_SECRET STUDIO_TASK_BUILDS
export GIT_SHA=compose-test STUDIO_RUNS=k3s

dc() { STUDIO_PORT=$port docker compose -p "$project" -f "$file" --env-file /dev/null "$@"; }
kubectl() { dc exec -T k3s kubectl "$@"; }
# server_python <code>: the last line the code prints in the server container, or of its error.
server_python() { dc exec -T server python -c "$1" 2>&1 | tail -n 1; }

# setting <name>: the server's value of a setting, as compose.yaml gives it.
setting() {
  dc config --format json | python3 -c 'import json, sys; print(json.load(sys.stdin)["services"]["server"]["environment"][sys.argv[1]])' "$1"
}
namespace=$(setting K8S_NAMESPACE)
account=$(setting K8S_JOB_SERVICE_ACCOUNT)
claim=$(setting K8S_JOB_STORAGE_CLAIM)
mount_path=$(setting K8S_JOB_STORAGE_MOUNT_PATH)
kubeconfig=$(setting KUBECONFIG)
runner_image=$(setting HARBOR_JOB_IMAGE)
marker=$mount_path/results/compose-runs-test/marker

failures=0
ok() { echo "ok   $1"; }
fail() {
  echo "FAIL $1"
  echo "  $2"
  failures=$((failures + 1))
}
expect() {
  if [ "$2" = "$3" ]; then ok "$1"; else fail "$1" "expected: $3 / got: $2"; fi
}

built_image=
test_image=
holder=$project-address-holder
k3s_address() { docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$(dc ps -q k3s)"; }
cleanup() {
  status=$?
  if [ "$status" -ne 0 ] || [ "$failures" -ne 0 ]; then
    dc ps -a || true
    dc logs --no-color || true
  fi
  docker rm -f "$holder" >/dev/null 2>&1 || true
  dc down --volumes --remove-orphans >/dev/null 2>&1 || true
  # Puts the tag back on the image the build made, in place of the relabelled test image.
  if [ -n "$built_image" ]; then
    docker tag "$built_image" "$runner_image" >/dev/null 2>&1 || true
  fi
  if [ -n "$test_image" ]; then
    docker image rm "$test_image" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT
trap 'exit 130' INT TERM

health() {
  id=$(dc ps -aq "$1")
  [ -n "$id" ] && docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$id"
}

# wait_healthy <service>: up to 5 minutes.
wait_healthy() {
  i=0
  until [ "$(health "$1" || true)" = healthy ]; do
    i=$((i + 1))
    if [ "$i" -gt 100 ]; then
      echo "$1 did not become healthy: $(health "$1" || true)" >&2
      return 1
    fi
    sleep 3
  done
}

# wait_exited <service>: up to 5 minutes. A server that was already running does not wait for
# runs-init, so `up -d` can return before runs-init is done.
wait_exited() {
  i=0
  until [ "$(docker inspect -f '{{.State.Status}}' "$(dc ps -aq "$1")" 2>/dev/null || true)" = exited ]; do
    i=$((i + 1))
    if [ "$i" -gt 100 ]; then
      echo "$1 did not exit" >&2
      return 1
    fi
    sleep 3
  done
}

# check_runs <label>: what every `up` must leave ready for a Run.
check_runs() {
  wait_healthy server
  ok "$1: server is healthy"
  wait_exited runs-init
  expect "$1: runs-init exited with code 0" \
    "$(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' "$(dc ps -aq runs-init)")" "exited 0"

  expect "$1: the runner's ServiceAccount is in $namespace" \
    "$(kubectl -n "$namespace" get serviceaccount "$account" -o name 2>&1 || true)" "serviceaccount/$account"
  expect "$1: the runner's Role is in $namespace" \
    "$(kubectl -n "$namespace" get role "$account" -o name 2>&1 || true)" "role.rbac.authorization.k8s.io/$account"
  expect "$1: the results claim is Bound" \
    "$(kubectl -n "$namespace" get pvc "$claim" -o jsonpath='{.status.phase}' 2>&1 || true)" Bound

  as="--as=system:serviceaccount:$namespace:$account"
  # `pods/exec` as one argument would ask about a pod named exec, not the subresource.
  expect "$1: the runner may create pods/exec" \
    "$(kubectl -n "$namespace" auth can-i create pods --subresource=exec "$as" 2>/dev/null || true)" yes
  expect "$1: the runner may not read pods/log" \
    "$(kubectl -n "$namespace" auth can-i get pods --subresource=log "$as" 2>/dev/null || true)" no
  expect "$1: the runner may create pods" "$(kubectl -n "$namespace" auth can-i create pods "$as" 2>/dev/null || true)" yes
  expect "$1: the runner may not create jobs" "$(kubectl -n "$namespace" auth can-i create jobs "$as" 2>/dev/null || true)" no

  if dc exec -T k3s crictl inspecti "$runner_image" >/dev/null 2>&1; then
    ok "$1: k3s has the runner image $runner_image"
  else
    fail "$1: k3s has the runner image $runner_image" "crictl inspecti $runner_image failed"
  fi

  if dc exec -T k3s crictl inspecti "$runner_image" 2>/dev/null | grep -q '"pinned": true'; then
    ok "$1: the runner image is pinned against image garbage collection"
  else
    fail "$1: the runner image is pinned against image garbage collection" "crictl inspecti shows no \"pinned\": true"
  fi

  # The server's own kubeconfig, used from inside k3s, where the name k3s resolves too.
  dc exec -T server cat "$kubeconfig" | dc exec -T k3s sh -c 'cat >/tmp/server-kubeconfig'
  as_server() { kubectl --kubeconfig /tmp/server-kubeconfig "$@" 2>/dev/null || true; }
  expect "$1: the server may create jobs in $namespace" "$(as_server -n "$namespace" auth can-i create jobs)" yes
  expect "$1: the server may read pod logs in $namespace" \
    "$(as_server -n "$namespace" auth can-i get pods --subresource=log)" yes
  expect "$1: the server may not get nodes" "$(as_server auth can-i get nodes)" no
  expect "$1: the server may not create jobs in kube-system" "$(as_server -n kube-system auth can-i create jobs)" no
  config=$(dc exec -T server cat "$kubeconfig" 2>&1 || true)
  if printf '%s\n' "$config" | grep -q '^ *token: ' && ! printf '%s\n' "$config" | grep -q client-certificate-data; then
    ok "$1: the server's kubeconfig has a token and no client certificate"
  else
    fail "$1: the server's kubeconfig has a token and no client certificate" "$(printf '%s\n' "$config" | sed -E 's/(token|-data): .*/\1: (hidden)/')"
  fi

  expect "$1: bench.is_configured() is True in the server" \
    "$(server_python 'from studio.services import bench; print(bench.is_configured())' || true)" True
  expect "$1: the server's providers/k8s answers JobNotFound for a missing Job" "$(server_python '
import asyncio
from studio.providers import k8s

async def main():
    try:
        await k8s.get_job_status("compose-runs-test-missing")
    except k8s.JobNotFound:
        print("JobNotFound")

asyncio.run(main())
' || true)" JobNotFound
}

echo "--- first up"
dc up -d
check_runs "first up"

# A pod in k3s writes to the claim as the runner does; the server, as uid 10001, reads it at the
# same path.
kubectl apply -f - >/dev/null <<EOF
apiVersion: v1
kind: Pod
metadata:
  name: compose-runs-test-writer
  namespace: $namespace
spec:
  restartPolicy: Never
  containers:
    - name: writer
      image: busybox:1.37
      command: ["sh", "-c", "mkdir -p $(dirname "$marker") && echo written-in-k3s > $marker"]
      volumeMounts:
        - name: results
          mountPath: $mount_path
  volumes:
    - name: results
      persistentVolumeClaim:
        claimName: $claim
EOF
kubectl -n "$namespace" wait --for=jsonpath='{.status.phase}'=Succeeded pod/compose-runs-test-writer --timeout=180s >/dev/null ||
  fail "a pod on the results claim finished" "$(kubectl -n "$namespace" describe pod compose-runs-test-writer 2>&1 || true)"
expect "the server reads at $marker what a k3s pod wrote to the claim" \
  "$(dc exec -T server cat "$marker" 2>&1 || true)" written-in-k3s
expect "the server reads it as uid 10001" "$(dc exec -T server id -u 2>&1 || true)" 10001

echo "--- task images"
build_registry=$(setting HARBOR_TASK_BUILD_REGISTRY)
buildkit=$(setting HARBOR_TASK_BUILDKIT_ADDRESS)
probe_image=$build_registry/tasks:compose-runs-test
buildkit_host=${buildkit#tcp://}
buildkit_port=${buildkit_host##*:}
buildkit_host=${buildkit_host%:*}
# What a runner does: look the image up, then build and push it. The sleep lets k3s's network policy
# controller admit the new pod, which a real runner's start up to its first build outlasts.
probe='sleep 5
curl -sf -m 5 -o /dev/null http://'$build_registry'/v2/ && echo registry-ok || echo registry-refused
buildctl --addr '$buildkit' debug workers >/dev/null 2>&1 && echo buildkit-ok || echo buildkit-refused
mkdir -p /tmp/context && printf "FROM busybox:1.37\nRUN echo built > /built\n" > /tmp/context/Dockerfile
buildctl --addr '$buildkit' build --frontend dockerfile.v0 --local context=/tmp/context \
  --local dockerfile=/tmp/context \
  --output type=image,name='$probe_image',push=true,registry.insecure=true >/dev/null 2>&1 &&
  echo pushed || echo build-refused'
# probe_job <name> <labels>: the probe's output from a Job pod with those pod labels.
probe_job() {
  kubectl apply -f - >/dev/null <<EOF
apiVersion: batch/v1
kind: Job
metadata:
  name: $1
  namespace: $namespace
spec:
  backoffLimit: 0
  template:
    metadata:
      labels: {$2}
    spec:
      restartPolicy: Never
      containers:
        - name: probe
          image: $runner_image
          command: ["sh", "-c", $(printf '%s' "$probe" | python3 -c 'import json, sys; print(json.dumps(sys.stdin.read()))')]
EOF
  kubectl -n "$namespace" wait --for=condition=complete "job/$1" --timeout=300s >/dev/null || true
  kubectl -n "$namespace" logs "job/$1" 2>&1 | tr '\n' ' ' | sed 's/ $//'
  kubectl -n "$namespace" delete job "$1" --wait=false >/dev/null 2>&1 || true
}
expect "a runner pod reaches the registry and pushes a build" \
  "$(probe_job compose-runs-test-runner 'run-id: compose-runs-test')" "registry-ok buildkit-ok pushed"
expect "k3s pulls the built image from the registry" \
  "$(dc exec -T k3s crictl pull "$probe_image" >/dev/null 2>&1 && echo pulled || echo not-pulled)" pulled
expect "a Job pod without the run-id label reaches neither" \
  "$(probe_job compose-runs-test-other '')" "registry-refused buildkit-refused build-refused"
# A task pod is a plain pod the runner creates. This one even carries the run-id label, so only the
# Job controller's label sets runners apart. It has busybox, not buildctl, so it only connects.
expect "a plain pod with the run-id label reaches neither the registry nor BuildKit" \
  "$(kubectl -n "$namespace" run compose-runs-test-task --rm -i --restart=Never --quiet \
    --labels=run-id=compose-runs-test --image=busybox:1.37 -- sh -c "sleep 5
wget -q -T 5 -O /dev/null http://$build_registry/v2/ 2>/dev/null && echo registry-reached || echo registry-refused
nc -w 5 $buildkit_host $buildkit_port </dev/null 2>/dev/null && echo buildkit-reached || echo buildkit-refused" 2>/dev/null | tr '\n' ' ' | sed 's/ $//')" \
  "registry-refused buildkit-refused"
# A Dockerfile step runs on the builder's own bridge, which the builder pod's firewall keeps off the
# registry and BuildKit. The name lookup shows that a refusal comes from the firewall, not from DNS,
# and the download that steps still reach the internet over HTTPS.
# Only the step's output lines (`#<step> <seconds> <text>`) count; the RUN line echoes the words too.
buildkit_name=$buildkit_host.$namespace.svc.cluster.local
probe='sleep 5
mkdir -p /tmp/step && printf "FROM busybox:1.37\nRUN nslookup '$buildkit_name' >/dev/null 2>&1 && echo step-dns-ok || echo step-dns-fail; wget -q -T 5 -O /dev/null http://'$build_registry'/v2/ && echo step-registry-reached || echo step-registry-refused; nc -w 5 '$buildkit_name' '$buildkit_port' </dev/null && echo step-buildkit-reached || echo step-buildkit-refused; wget -q -T 20 -O /dev/null https://pypi.org/simple/pip/ 2>/dev/null && echo step-https-ok || echo step-https-fail\n" >/tmp/step/Dockerfile
buildctl --addr '$buildkit' build --progress=plain --no-cache --frontend dockerfile.v0 \
  --local context=/tmp/step --local dockerfile=/tmp/step 2>&1 |
  grep -oE "^#[0-9]+ [0-9.]+ step-[a-z-]+" | sed "s/.* //"'
expect "a Dockerfile step reaches neither the registry nor BuildKit" \
  "$(probe_job compose-runs-test-step 'run-id: compose-runs-test')" \
  "step-dns-ok step-registry-refused step-buildkit-refused step-https-ok"
# A retried init container meets its earlier rules in the pod's network, so the setup runs again
# here: it must succeed and leave the rules exactly as they were.
firewall=$(kubectl -n "$namespace" get deploy buildkitd \
  -o jsonpath='{.spec.template.spec.initContainers[0].command[2]}')
expect "the builder's firewall setup runs again and leaves the rules as they were" \
  "$(kubectl -n "$namespace" exec deploy/buildkitd -c buildkitd -- sh -ec "rules() {
  iptables -S build-steps; iptables -S CNI-ADMIN; iptables -S INPUT; iptables -t mangle -S FORWARD
}
before=\$(rules)
$firewall
[ \"\$(rules)\" = \"\$before\" ] && echo unchanged || echo changed" 2>/dev/null)" unchanged

echo "--- down and up"
address_before=$(k3s_address)
dc down
if docker volume ls -q | grep -qx "${project}_runs"; then
  ok "the results volume ${project}_runs stays after down"
else
  fail "the results volume ${project}_runs stays after down" "$(docker volume ls -q)"
fi
# Two containers take the network's first addresses before k3s starts, so k3s comes back with
# another address than the stored node had, as it can after a reboot.
dc up -d postgres
docker run -d --name "$holder" --network "${project}_default" busybox:1.37 sleep 3600 >/dev/null
dc up -d
address_after=$(k3s_address)
if [ "$address_after" != "$address_before" ]; then
  ok "k3s came back with another container address ($address_before, now $address_after)"
else
  fail "k3s came back with another container address" "both $address_before"
fi
check_runs "after down and up"
expect "the k3s node keeps its InternalIP" \
  "$(kubectl get node k3s -o jsonpath='{.status.addresses[?(@.type=="InternalIP")].address}' 2>&1 || true)" 192.0.2.10
docker rm -f "$holder" >/dev/null
expect "the result written before down is still read" "$(dc exec -T server cat "$marker" 2>&1 || true)" written-in-k3s

echo "--- a new runner image"
# A rebuild keeps the tag, so give the tag to an image with a label the old one lacks, and `up`.
built_image=$(docker image inspect -f '{{.Id}}' "$runner_image")
stamp=compose-runs-test-$(date +%s)
test_image=$(printf 'FROM %s\nLABEL org.agent-studio.compose-test=%s\n' "$runner_image" "$stamp" |
  docker build -q -t "$runner_image" -)
dc up -d
wait_healthy server
wait_exited runs-init
if dc exec -T k3s crictl inspecti "$runner_image" 2>/dev/null | grep -q "$stamp"; then
  ok "after up, k3s runs the image the tag points to now"
else
  fail "after up, k3s runs the image the tag points to now" "label $stamp not found in k3s's $runner_image"
fi

echo "--- task image builds off"
STUDIO_TASK_BUILDS=off dc up -d
wait_healthy server
wait_exited runs-init
expect "with builds off, k3s has no task image builder or registry" \
  "$(kubectl -n "$namespace" get deploy,svc,networkpolicy -o name 2>&1 | grep -E 'buildkitd|task-image-registry' || true)" ""
expect "with builds off, the server has no task image builder" \
  "$(STUDIO_TASK_BUILDS=off dc exec -T server printenv HARBOR_TASK_BUILDKIT_ADDRESS HARBOR_TASK_BUILD_REGISTRY 2>&1 |
    tr '\n' '|')" "||"

if [ "$failures" -ne 0 ]; then
  echo "$failures check(s) failed." >&2
  exit 1
fi
echo "All checks passed."
