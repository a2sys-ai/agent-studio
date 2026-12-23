#!/bin/sh
# Prepares k3s for the server's Runs. runs-init (k3s.yaml) runs it on every `up`, with the
# server's Run settings in its environment, so each step leaves a prepared cluster as it is.
set -eu
set -o pipefail

fail() {
  echo "init-k3s: $1" >&2
  exit 1
}

[ "$K8S_NAMESPACE" = "$HARBOR_TASK_NAMESPACE" ] ||
  fail "K8S_NAMESPACE and HARBOR_TASK_NAMESPACE must be the same namespace"

# The server's own account. Its Role has the rules the Helm chart gives the server, so a missing
# permission shows up in this install too.
server_account=agent-studio-server
server_token=$server_account-token

k3s=$(docker ps -q --filter "label=com.docker.compose.project=$COMPOSE_PROJECT" \
  --filter label=com.docker.compose.service=k3s)
[ -n "$k3s" ] && [ "$(printf '%s\n' "$k3s" | wc -l)" -eq 1 ] ||
  fail "expected one running k3s container in project $COMPOSE_PROJECT, found: ${k3s:-none}"
in_k3s() { docker exec -i "$k3s" "$@"; }

# Every time, because a rebuild keeps the tag: k3s then runs the image of the last build.
echo "init-k3s: loading $HARBOR_JOB_IMAGE into k3s"
docker image save "$HARBOR_JOB_IMAGE" | in_k3s ctr -n k8s.io images import - >/dev/null
# Pinned, so that the kubelet's image garbage collection never removes it between Runs: no
# registry has it to pull again. containerd stores Docker Hub names in full, as Docker does.
case $HARBOR_JOB_IMAGE in
  *.*/* | *:*/* | localhost/*) reference=$HARBOR_JOB_IMAGE ;;
  */*) reference=docker.io/$HARBOR_JOB_IMAGE ;;
  *) reference=docker.io/library/$HARBOR_JOB_IMAGE ;;
esac
in_k3s ctr -n k8s.io images label "$reference" io.cri-containerd.pinned=pinned >/dev/null

# The runner's Role has the rules harbor/README.md lists under "ServiceAccount permissions".
# The PersistentVolume is the results volume as k3s mounts it; hostPath does not enforce the
# capacity, which is there because a PersistentVolume needs one.
echo "init-k3s: applying the namespace, the runner's and the server's ServiceAccounts and the results claim"
in_k3s kubectl apply -f - <<EOF
apiVersion: v1
kind: Namespace
metadata:
  name: $K8S_NAMESPACE
---
apiVersion: v1
kind: ServiceAccount
metadata:
  name: $K8S_JOB_SERVICE_ACCOUNT
  namespace: $K8S_NAMESPACE
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: $K8S_JOB_SERVICE_ACCOUNT
  namespace: $K8S_NAMESPACE
rules:
  - apiGroups: [""]
    resources: ["pods"]
    verbs: ["create", "get", "delete"]
  - apiGroups: [""]
    resources: ["pods/exec"]
    verbs: ["create", "get"]
  - apiGroups: ["networking.k8s.io"]
    resources: ["networkpolicies"]
    verbs: ["create", "patch", "delete"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: $K8S_JOB_SERVICE_ACCOUNT
  namespace: $K8S_NAMESPACE
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: Role
  name: $K8S_JOB_SERVICE_ACCOUNT
subjects:
  - kind: ServiceAccount
    name: $K8S_JOB_SERVICE_ACCOUNT
    namespace: $K8S_NAMESPACE
---
apiVersion: v1
kind: PersistentVolume
metadata:
  name: $K8S_NAMESPACE-$K8S_JOB_STORAGE_CLAIM
spec:
  capacity:
    storage: 100Gi
  accessModes: ["ReadWriteOnce"]
  persistentVolumeReclaimPolicy: Retain
  storageClassName: ""
  hostPath:
    path: $K8S_JOB_STORAGE_MOUNT_PATH
    type: Directory
  claimRef:
    namespace: $K8S_NAMESPACE
    name: $K8S_JOB_STORAGE_CLAIM
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: $K8S_JOB_STORAGE_CLAIM
  namespace: $K8S_NAMESPACE
spec:
  accessModes: ["ReadWriteOnce"]
  storageClassName: ""
  volumeName: $K8S_NAMESPACE-$K8S_JOB_STORAGE_CLAIM
  resources:
    requests:
      storage: 100Gi
---
apiVersion: v1
kind: ServiceAccount
metadata:
  name: $server_account
  namespace: $K8S_NAMESPACE
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: $server_account
  namespace: $K8S_NAMESPACE
rules:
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
    verbs: ["create", "patch", "delete"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: $server_account
  namespace: $K8S_NAMESPACE
roleRef:
  apiGroup: rbac.authorization.k8s.io
  kind: Role
  name: $server_account
subjects:
  - kind: ServiceAccount
    name: $server_account
    namespace: $K8S_NAMESPACE
---
# A token that does not expire, unlike the client certificate in k3s's admin kubeconfig, which
# k3s renews only in its own copy. The server keeps working after a restart without `up`.
apiVersion: v1
kind: Secret
type: kubernetes.io/service-account-token
metadata:
  name: $server_token
  namespace: $K8S_NAMESPACE
  annotations:
    kubernetes.io/service-account.name: $server_account
EOF
in_k3s kubectl -n "$K8S_NAMESPACE" wait --for=jsonpath='{.status.phase}'=Bound \
  "pvc/$K8S_JOB_STORAGE_CLAIM" --timeout=120s

# The builder and registry for tasks that declare no docker_image (harbor/agents/kubernetes_environment.py).
# Both live in k3s because runner pods resolve only cluster and public names, not Compose services.
# The registry takes a host port on the node IP, where containerd pulls from (k3s-registries.yaml)
# and BuildKit pushes to; runners reach BuildKit through its Service. Neither asks for credentials,
# so network policies admit only runner pods (Job pods with the server's run-id label), BuildKit and
# the node: a task pod can neither build nor replace an image that later Runs take from the cache.
# Their data is in the task-images volume (k3s.yaml). STUDIO_TASK_BUILDS=off leaves the two
# settings empty (task-builds-off.env), and the builder and registry are removed; the volume stays.
if [ -z "${HARBOR_TASK_BUILD_REGISTRY:-}" ]; then
  echo "init-k3s: task image builds are off, removing the task image builder and registry"
  in_k3s kubectl -n "$K8S_NAMESPACE" delete --ignore-not-found deployment/buildkitd \
    deployment/task-image-registry service/buildkitd networkpolicy/buildkitd \
    networkpolicy/task-image-registry
else
  task_images=/var/lib/agent-studio/task-images
  node_ip=${HARBOR_TASK_BUILD_REGISTRY%:*}
  registry_port=${HARBOR_TASK_BUILD_REGISTRY##*:}
  echo "init-k3s: applying the task image builder and registry"
  in_k3s kubectl apply -f - <<EOF
apiVersion: apps/v1
kind: Deployment
metadata:
  name: task-image-registry
  namespace: $K8S_NAMESPACE
spec:
  replicas: 1
  strategy:
    type: Recreate
  selector:
    matchLabels:
      app: task-image-registry
  template:
    metadata:
      labels:
        app: task-image-registry
    spec:
      automountServiceAccountToken: false
      containers:
        - name: registry
          image: registry:3.1.4
          ports:
            - containerPort: 5000
              hostIP: $node_ip
              hostPort: $registry_port
          volumeMounts:
            - name: data
              mountPath: /var/lib/registry
      volumes:
        - name: data
          hostPath:
            path: $task_images/registry
            type: DirectoryOrCreate
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: buildkitd
  namespace: $K8S_NAMESPACE
spec:
  replicas: 1
  strategy:
    type: Recreate
  selector:
    matchLabels:
      app: buildkitd
  template:
    metadata:
      labels:
        app: buildkitd
    spec:
      automountServiceAccountToken: false
      # Dockerfile steps run on their own bridge (BuildKit's default 10.10.0.0/16). Without these
      # rules a step reaches the registry and BuildKit as the builder does, and could replace another
      # task's image. Steps keep the internet and k3s's DNS (10.43.0.10); 10.42.0.0/15 is k3s's
      # default pod and service ranges. The MSS clamp fits the steps' packets into the pod
      # network's smaller MTU, without which HTTPS downloads stall.
      initContainers:
        - name: isolate-build-steps
          image: moby/buildkit:v0.35.2
          command:
            - sh
            - -ec
            - |
              # A retried init container finds the rules of its earlier try in the pod's network.
              iptables -N build-steps || iptables -F build-steps
              iptables -A build-steps -d 10.43.0.10 -p udp --dport 53 -j RETURN
              iptables -A build-steps -d 10.43.0.10 -p tcp --dport 53 -j RETURN
              iptables -A build-steps -d $node_ip -j DROP
              iptables -A build-steps -d 10.42.0.0/15 -j DROP
              # The bridge's firewall plugin accepts the steps' traffic in FORWARD before any rule
              # added there, and checks CNI-ADMIN first, a chain it leaves to the administrator.
              iptables -N CNI-ADMIN || iptables -F CNI-ADMIN
              iptables -A CNI-ADMIN -s 10.10.0.0/16 -j build-steps
              iptables -C INPUT -s 10.10.0.0/16 -j DROP || iptables -I INPUT -s 10.10.0.0/16 -j DROP
              mss="-s 10.10.0.0/16 -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --clamp-mss-to-pmtu"
              iptables -t mangle -C FORWARD \$mss || iptables -t mangle -A FORWARD \$mss
          securityContext:
            capabilities:
              add: ["NET_ADMIN"]
      containers:
        - name: buildkitd
          image: moby/buildkit:v0.35.2
          args: ["--oci-worker-net=bridge", "--addr", "unix:///run/buildkit/buildkitd.sock", "--addr", "tcp://0.0.0.0:1234"]
          # BuildKit runs each Dockerfile step in a container of its own.
          securityContext:
            privileged: true
          readinessProbe:
            exec:
              command: ["buildctl", "debug", "workers"]
          volumeMounts:
            - name: cache
              mountPath: /var/lib/buildkit
      volumes:
        - name: cache
          hostPath:
            path: $task_images/buildkit
            type: DirectoryOrCreate
---
apiVersion: v1
kind: Service
metadata:
  name: buildkitd
  namespace: $K8S_NAMESPACE
spec:
  selector:
    app: buildkitd
  ports:
    - port: 1234
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: buildkitd
  namespace: $K8S_NAMESPACE
spec:
  podSelector:
    matchLabels:
      app: buildkitd
  policyTypes: ["Ingress"]
  ingress:
    - from:
        - podSelector:
            matchExpressions:
              - key: batch.kubernetes.io/job-name
                operator: Exists
              - key: run-id
                operator: Exists
      ports:
        - port: 1234
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: task-image-registry
  namespace: $K8S_NAMESPACE
spec:
  podSelector:
    matchLabels:
      app: task-image-registry
  policyTypes: ["Ingress"]
  ingress:
    - from:
        - podSelector:
            matchExpressions:
              - key: batch.kubernetes.io/job-name
                operator: Exists
              - key: run-id
                operator: Exists
        - podSelector:
            matchLabels:
              app: buildkitd
        # containerd pulling for the kubelet.
        - ipBlock:
            cidr: $node_ip/32
      ports:
        - port: 5000
EOF
  in_k3s kubectl -n "$K8S_NAMESPACE" rollout status deployment/task-image-registry --timeout=300s
  in_k3s kubectl -n "$K8S_NAMESPACE" rollout status deployment/buildkitd --timeout=300s
fi

# Kubernetes fills in the token and the cluster CA shortly after the Secret is created.
i=0
until token=$(in_k3s kubectl -n "$K8S_NAMESPACE" get secret "$server_token" -o jsonpath='{.data.token}') &&
  [ -n "$token" ]; do
  i=$((i + 1))
  [ "$i" -le 60 ] || fail "secret $server_token got no token"
  sleep 1
done
ca=$(in_k3s kubectl -n "$K8S_NAMESPACE" get secret "$server_token" -o jsonpath='{.data.ca\.crt}')
[ -n "$ca" ] || fail "secret $server_token has no ca.crt"

# The server runs as uid 10001 (the root Dockerfile) and reaches k3s by its service name, which
# k3s puts in its certificate.
echo "init-k3s: writing $KUBECONFIG"
umask 077
cat >"$KUBECONFIG.tmp" <<EOF
apiVersion: v1
kind: Config
clusters:
  - name: k3s
    cluster:
      server: https://k3s:6443
      certificate-authority-data: $ca
users:
  - name: $server_account
    user:
      token: $(printf '%s' "$token" | base64 -d)
contexts:
  - name: k3s
    context:
      cluster: k3s
      user: $server_account
      namespace: $K8S_NAMESPACE
current-context: k3s
EOF
chown 10001 "$KUBECONFIG.tmp"
mv -f "$KUBECONFIG.tmp" "$KUBECONFIG"
echo "init-k3s: done"
