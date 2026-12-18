{{/* Chart name. */}}
{{- define "agent-studio.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/* Resource name prefix: release name and chart name. */}}
{{- define "agent-studio.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{- define "agent-studio.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: {{ include "agent-studio.name" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}

{{- define "agent-studio.selectorLabels" -}}
app.kubernetes.io/name: {{ include "agent-studio.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/component: server
{{- end }}

{{- define "agent-studio.postgresql.selectorLabels" -}}
app.kubernetes.io/name: {{ include "agent-studio.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/component: postgresql
{{- end }}

{{- define "agent-studio.secretName" -}}
{{- include "agent-studio.fullname" . }}
{{- end }}

{{/*
PostgreSQL StatefulSet and Service name, at most 52 characters: the StatefulSet controller
adds a hash to the name in a 63-character pod label, and a longer name gets no pod.
*/}}
{{- define "agent-studio.postgresql.fullname" -}}
{{- printf "%s-postgresql" (include "agent-studio.fullname" . | trunc 41 | trimSuffix "-") }}
{{- end }}

{{/* True (non-empty) when the chart runs its own PostgreSQL. */}}
{{- define "agent-studio.postgresql.enabled" -}}
{{- if not .Values.externalDatabase.url }}true{{ end }}
{{- end }}

{{/*
Server image. A tag that is not a string is refused rather than converted: YAML has already
read an unquoted 1.10 as 1.1 and 20261218 as a float, so the converted tag names another image.
Null means not given and, like an empty tag, takes the chart's appVersion.
*/}}
{{- define "agent-studio.image" -}}
{{- $tag := .Values.image.tag }}
{{- if not (or (kindIs "string" $tag) (kindIs "invalid" $tag)) }}
{{- fail (printf "image.tag must be a string, got %s %v: quote it in the values file (tag: \"1.10\") or pass it with --set-string image.tag=<tag>" (kindOf $tag) $tag) }}
{{- end }}
{{- printf "%s:%s" .Values.image.repository ($tag | default .Chart.AppVersion) }}
{{- end }}

{{/*
The GitHub token without surrounding whitespace; empty when not given or blank. Values without
a github key, such as `helm upgrade --reuse-values` from a release that predates it, mean none.
*/}}
{{- define "agent-studio.githubToken" -}}
{{- (.Values.github | default dict).token | default "" | toString | trim }}
{{- end }}

{{/* Older `--reuse-values` releases may have no initialAdmin key, which means none. The password
is used as given, untrimmed, as the server reads it. */}}
{{- define "agent-studio.initialAdminEmail" -}}
{{- (.Values.initialAdmin | default dict).email | default "" | toString | trim }}
{{- end }}

{{- define "agent-studio.initialAdminPassword" -}}
{{- (.Values.initialAdmin | default dict).password | default "" | toString }}
{{- end }}

{{- define "agent-studio.initialAdminSecretName" -}}
{{- printf "%s-initial-admin" (include "agent-studio.fullname" . | trunc 52 | trimSuffix "-") }}
{{- end }}

{{/* Secret that holds only the GitHub token (templates/github-secret.yaml). */}}
{{- define "agent-studio.githubSecretName" -}}
{{- printf "%s-github" (include "agent-studio.fullname" . | trunc 56 | trimSuffix "-") }}
{{- end }}

{{/*
Secret values, as a dict of base64-encoded strings.

A key given in the values wins. Otherwise the value already stored in the release's
Secret is kept, so upgrades and restarts never change it. Only the first install
generates a new one. `lookup` returns nothing under `helm template` and
`--dry-run`, so those print freshly generated values that are never applied.
*/}}
{{- define "agent-studio.secretData" -}}
{{- $stored := dict }}
{{- $secret := lookup "v1" "Secret" .Release.Namespace (include "agent-studio.secretName" .) }}
{{- if and $secret $secret.data }}
{{- $stored = $secret.data }}
{{- end }}
{{- $data := dict }}

{{- if not (has .Values.env (list "dev" "staging" "production")) }}
{{- fail (printf "env must be dev, staging or production, got %q: local and demo keep data in a throwaway SQLite file" .Values.env) }}
{{- end }}

{{- with .Values.auth.sessionSecret }}
{{- /* Count characters like the server does, not bytes; a blank key counts as missing there. */}}
{{- if or (not (trim .)) (lt (len (splitList "" .)) 32) }}
{{- fail "auth.sessionSecret must be at least 32 characters and not blank" }}
{{- end }}
{{- $_ := set $data "SESSION_SECRET" (b64enc .) }}
{{- else }}
{{- /* Draw once per render: deployment.yaml includes this helper again to salt its checksum, and a
second draw would salt it with a value the Secret never stores. */}}
{{- if not (hasKey .Values "generatedSessionSecret") }}
{{- $_ := set .Values "generatedSessionSecret" (randAlphaNum 48 | b64enc) }}
{{- end }}
{{- $_ := set $data "SESSION_SECRET" (get $stored "SESSION_SECRET" | default (get .Values "generatedSessionSecret")) }}
{{- end }}

{{- with .Values.auth.encryptionKey }}
{{- /* The server's Fernet also accepts standard base64 (+ and /) and surrounding whitespace.
Store the urlsafe spelling of the same 32 bytes, so a key moved from another install
still decrypts its stored API keys. */}}
{{- $key := trim . | replace "+" "-" | replace "/" "_" }}
{{- if not (regexMatch "^[A-Za-z0-9_-]{43}=$" $key) }}
{{- fail "auth.encryptionKey must be a Fernet key: base64 of 32 bytes, 44 characters ending in =" }}
{{- end }}
{{- $_ := set $data "ENCRYPTION_KEY" (b64enc $key) }}
{{- else }}
{{- $generated := randBytes 32 | replace "+" "-" | replace "/" "_" }}
{{- $_ := set $data "ENCRYPTION_KEY" (get $stored "ENCRYPTION_KEY" | default (b64enc $generated)) }}
{{- end }}

{{- with .Values.google.allowedEmailDomain }}
{{- /* The server matches it against lowercased emails and Google's hd claim, so "@example.com",
"Example.com" or "example.com." would refuse every sign-in or every new editor. */}}
{{- if not (regexMatch "^[a-z0-9]([a-z0-9-]*[a-z0-9])?([.][a-z0-9]([a-z0-9-]*[a-z0-9])?)+$" .) }}
{{- fail (printf "google.allowedEmailDomain must be a bare lowercase domain such as example.com, got %q" .) }}
{{- end }}
{{- end }}

{{- /* Blank counts as empty, as on the server. */}}
{{- $googleId := .Values.google.clientId | default "" | toString | trim }}
{{- $googleSecret := .Values.google.clientSecret | default "" | toString | trim }}
{{- if and (or $googleId $googleSecret) (not (and $googleId $googleSecret)) }}
{{- fail "google.clientId and google.clientSecret must be set together, or both left empty" }}
{{- end }}
{{- with .Values.google.clientSecret }}
{{- $_ := set $data "GOOGLE_CLIENT_SECRET" (b64enc .) }}
{{- end }}

{{- if and (or (include "agent-studio.initialAdminEmail" .) (include "agent-studio.initialAdminPassword" .)) (not (and (include "agent-studio.initialAdminEmail" .) (include "agent-studio.initialAdminPassword" .))) }}
{{- fail "initialAdmin.email and initialAdmin.password must be set together, or both left empty" }}
{{- end }}

{{- if .Values.externalDatabase.url }}
{{- if not (hasPrefix "postgresql+asyncpg://" .Values.externalDatabase.url) }}
{{- fail "externalDatabase.url must start with postgresql+asyncpg://" }}
{{- end }}
{{- $_ := set $data "DATABASE_URL" (b64enc .Values.externalDatabase.url) }}
{{- /* Keep the bundled database's password: its volume outlives the StatefulSet and still
holds that password if externalDatabase.url is removed again. */}}
{{- with get $stored "POSTGRES_PASSWORD" }}
{{- $_ := set $data "POSTGRES_PASSWORD" . }}
{{- end }}
{{- else }}
{{- $password := "" }}
{{- with .Values.postgresql.auth.password }}
{{- if not (regexMatch "^[A-Za-z0-9._~-]+$" .) }}
{{- fail "postgresql.auth.password may hold only letters, digits and . _ ~ -" }}
{{- end }}
{{- $password = . }}
{{- else }}
{{- $password = get $stored "POSTGRES_PASSWORD" | default (randAlphaNum 32 | b64enc) | b64dec }}
{{- end }}
{{- $auth := .Values.postgresql.auth }}
{{- range $name, $value := dict "username" $auth.username "database" $auth.database }}
{{- if not (regexMatch "^[A-Za-z0-9._~-]+$" (toString $value)) }}
{{- fail (printf "postgresql.auth.%s may hold only letters, digits and . _ ~ -" $name) }}
{{- end }}
{{- end }}
{{- $url := printf "postgresql+asyncpg://%s:%s@%s:5432/%s" $auth.username $password (include "agent-studio.postgresql.fullname" .) $auth.database }}
{{- $_ := set $data "POSTGRES_PASSWORD" (b64enc $password) }}
{{- $_ := set $data "DATABASE_URL" (b64enc $url) }}
{{- end }}
{{- toYaml $data }}
{{- end }}

{{/*
Environment of the server and its migration. Both read the same settings: the migration
loads them through the server's config, which runs the same startup checks.
*/}}
{{- define "agent-studio.serverEnv" -}}
env:
  - name: ENV
    value: {{ .Values.env | quote }}
  - name: PUBLIC_BASE_URL
    value: {{ .Values.publicBaseUrl | quote }}
  - name: GOOGLE_CLIENT_ID
    value: {{ .Values.google.clientId | quote }}
  - name: ALLOWED_EMAIL_DOMAIN
    value: {{ .Values.google.allowedEmailDomain | quote }}
  {{- with include "agent-studio.initialAdminEmail" . }}
  - name: INITIAL_ADMIN_EMAIL
    value: {{ . | quote }}
  {{- end }}
  {{- with .Values.allowedPrivateLlmHosts }}
  - name: ALLOWED_PRIVATE_LLM_HOSTS
    value: {{ . | quote }}
  {{- end }}
  - name: LOG_LEVEL
    value: {{ .Values.logLevel | quote }}
  {{- /* Unset leaves the server's default; "" is passed on, because it hides the entry. */}}
  {{- if not (kindIs "invalid" .Values.issueReportUrl) }}
  - name: ISSUE_REPORT_URL
    value: {{ .Values.issueReportUrl | quote }}
  {{- end }}
  {{- if include "agent-studio.runs.enabled" . }}
  {{- $mountPath := include "agent-studio.runs.mountPath" . }}
  # Runner Jobs run in the release's namespace, and so do their task pods: each task pod is
  # owned by its runner pod, and Kubernetes accepts only an owner in the same namespace.
  - name: HARBOR_ENVIRONMENT
    value: kubernetes
  - name: HARBOR_JOB_IMAGE
    value: {{ include "agent-studio.runs.runnerImage" . | quote }}
  - name: K8S_JOB_SERVICE_ACCOUNT
    value: {{ include "agent-studio.runnerServiceAccountName" . | quote }}
  - name: K8S_NAMESPACE
    value: {{ .Release.Namespace | quote }}
  - name: HARBOR_TASK_NAMESPACE
    value: {{ .Release.Namespace | quote }}
  # Every runtime names its own adapter, so this one is never run, but the server refuses
  # Run submission when it is empty.
  - name: HARBOR_AGENT
    value: agents.terminus_2_agent:Terminus2Agent
  - name: HARBOR_RESULTS_URI
    value: {{ printf "file://%s/results" $mountPath | quote }}
  - name: AGENT_TRACE_URI
    value: {{ printf "file://%s/spans" $mountPath | quote }}
  - name: K8S_JOB_STORAGE_CLAIM
    value: {{ include "agent-studio.runs.claimName" . | quote }}
  - name: K8S_JOB_STORAGE_MOUNT_PATH
    value: {{ $mountPath | quote }}
  {{- end }}
  {{- with .Values.extraEnv }}
  {{- toYaml . | nindent 2 }}
  {{- end }}
envFrom:
  - secretRef:
      name: {{ include "agent-studio.secretName" . }}
  {{- if include "agent-studio.initialAdminPassword" . }}
  # Optional so a Secret missing at restart reaches the server, which then refuses to start
  # with its own message about the missing password.
  - secretRef:
      name: {{ include "agent-studio.initialAdminSecretName" . }}
      optional: true
  {{- end }}
  {{- if include "agent-studio.githubToken" . }}
  # Optional: an upgrade that removes the token deletes this Secret while pods of the old
  # ReplicaSet still name it, and one of them restarting must not fail to start.
  - secretRef:
      name: {{ include "agent-studio.githubSecretName" . }}
      optional: true
  {{- end }}
{{- end }}

{{/*
The runner image; Runs are on only when it is given. Values without a runs key, such as
`helm upgrade --reuse-values` from a release that predates it, mean off.
*/}}
{{- define "agent-studio.runs.runnerImage" -}}
{{- (.Values.runs | default dict).runnerImage | default "" | toString | trim }}
{{- end }}

{{/* True (non-empty) when Runs are on. */}}
{{- define "agent-studio.runs.enabled" -}}
{{- if include "agent-studio.runs.runnerImage" . }}true{{ end }}
{{- end }}

{{/*
The results volume's values, with the chart's defaults for missing keys: `helm upgrade
--reuse-values --set runs.runnerImage=...` on a release that predates them has none.
*/}}
{{- define "agent-studio.runs.storage" -}}
{{- $defaults := dict "size" "20Gi" "accessModes" (list "ReadWriteOnce") "mountPath" "/var/lib/agent-studio/runs" }}
{{- $given := ((.Values.runs | default dict).storage | default dict) }}
{{- toYaml (merge (deepCopy $given) $defaults) }}
{{- end }}

{{/*
Path where the server pod and every runner pod mount the results volume. The server refuses
to start unless it is absolute, and / would put the volume over the whole filesystem.
*/}}
{{- define "agent-studio.runs.mountPath" -}}
{{- $given := (include "agent-studio.runs.storage" . | fromYaml).mountPath | default "" | toString }}
{{- $path := trimSuffix "/" $given }}
{{- if not (regexMatch "^/[^[:space:]]+$" $path) }}
{{- fail (printf "runs.storage.mountPath must be an absolute path other than /, got %q" $given) }}
{{- end }}
{{- $path }}
{{- end }}

{{/* Claim the results volume lives on: runs.storage.existingClaim, or the one the chart creates. */}}
{{- define "agent-studio.runs.existingClaim" -}}
{{- ((.Values.runs | default dict).storage | default dict).existingClaim | default "" | toString | trim }}
{{- end }}

{{- define "agent-studio.runs.claimName" -}}
{{- include "agent-studio.runs.existingClaim" . | default (printf "%s-runs" (include "agent-studio.fullname" . | trunc 58 | trimSuffix "-")) }}
{{- end }}

{{/* ServiceAccount the server runs as when Runs are on. */}}
{{- define "agent-studio.serverServiceAccountName" -}}
{{- printf "%s-server" (include "agent-studio.fullname" . | trunc 56 | trimSuffix "-") }}
{{- end }}

{{/* ServiceAccount every runner Job's pod runs as. */}}
{{- define "agent-studio.runnerServiceAccountName" -}}
{{- printf "%s-runner" (include "agent-studio.fullname" . | trunc 56 | trimSuffix "-") }}
{{- end }}
