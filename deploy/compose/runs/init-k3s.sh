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
