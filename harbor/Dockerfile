# harbor-runner: the harbor image agent-studio starts as a Kubernetes Job.
# Build with a second context for the fork engine package:
#   docker buildx build --platform linux/amd64 \
#     -f harbor/Dockerfile --build-context fork=backend/src/studio/fork \
#     -t <registry>/harbor-runner:<tag> \
#     --push harbor

# `GCLOUD=false` builds the runner without the gcloud CLI, for `HARBOR_ENVIRONMENT=kubernetes`.
ARG GCLOUD=true

# Static tools the adapters upload into task containers (`agents/static_tools.py`).
# Built with musl so they do not depend on the task image's OS or apt repositories.
FROM alpine:3.20 AS tmux-static
ARG TMUX_VERSION=3.5a
ARG TMUX_SHA256=16216bd0877170dfcc64157085ba9013610b12b082548c7c9542cc0103198951
RUN apk add --no-cache build-base bison curl libevent-dev libevent-static ncurses-dev ncurses-static \
 && curl -fsSLo /tmp/tmux.tar.gz \
    "https://github.com/tmux/tmux/releases/download/${TMUX_VERSION}/tmux-${TMUX_VERSION}.tar.gz" \
 && echo "${TMUX_SHA256}  /tmp/tmux.tar.gz" | sha256sum -c - \
 && tar xzf /tmp/tmux.tar.gz -C /tmp \
 && cd "/tmp/tmux-${TMUX_VERSION}" \
 && ./configure --enable-static \
 && make -j"$(nproc)" \
 && strip tmux \
 && install -D -m 755 tmux /out/tmux

# harbor's gke provider exits in preflight without the gcloud binary and a kubeconfig,
# and builds task images with gcloud builds submit (harbor 0.25.0 environments/gke.py).
FROM gcr.io/google.com/cloudsdktool/google-cloud-cli:578.0.0-slim AS runner-base-gcloud-true

# The kubeconfig from get-credentials gets its token through the auth plugin.
# busybox-static is uploaded to probe each phase's network policy (`agents/egress_policy.py`).
RUN apt-get update \
 && apt-get install -y --no-install-recommends google-cloud-cli-gke-gcloud-auth-plugin busybox-static \
 && rm -rf /var/lib/apt/lists/*

# The same Debian release as the gcloud base, installing what that base would have provided.
FROM debian:trixie-slim AS runner-base-gcloud-false
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl git openssh-client tmux \
    busybox-static \
 && rm -rf /var/lib/apt/lists/*
# The BuildKit client that builds tasks without a declared image (`agents/kubernetes_environment.py`).
COPY --from=moby/buildkit:v0.35.2 /usr/bin/buildctl /usr/local/bin/buildctl

FROM runner-base-gcloud-${GCLOUD}
COPY --from=tmux-static /out/ /opt/static-tools/

# harbor requires Python >=3.12; a uv-managed one makes the base image's python irrelevant.
# harbor is pinned because the patches and adapters target that version's gke provider.
COPY --from=ghcr.io/astral-sh/uv:0.11.26 /uv /usr/local/bin/uv
ENV UV_PYTHON_INSTALL_DIR=/opt/uv-python \
    UV_TOOL_DIR=/opt/uv-tools \
    UV_TOOL_BIN_DIR=/usr/local/bin
# kubernetes 37.0.0+ fixes `WSClient.update` missing frames left in the SSL buffer (upstream
# kubernetes-client/python PRs 2650 and 2651). `>=37.0.0` would downgrade litellm and openai.
# LiteLLM matches `LITELLM_VERSION` in `backend/src/studio/services/option_drops.py`, which
# predicts the parameters harbor's `drop_params` drops.
RUN uv tool install --python 3.12 --with google-cloud-storage==3.4.1 \
    --with kubernetes==37.0.1 --with litellm==1.111.1 "harbor[gke]==0.25.0"

# Each patch's module docstring says why it exists and when to remove it.
# A patch stops the build when its anchor is not found.
COPY patches/kubernetes_ws_buffer.py patches/ws_client_read_released.txt \
     patches/ws_client_read_patched.txt patches/ws_client_append_released.txt \
     patches/ws_client_append_patched.txt /opt/patches/
RUN /opt/uv-tools/harbor/bin/python /opt/patches/kubernetes_ws_buffer.py \
    "$(/opt/uv-tools/harbor/bin/python -c 'from kubernetes.stream import ws_client; print(ws_client.__file__)')"

COPY patches/gke_binary_tar.py patches/gke_download_file_released.txt \
     patches/gke_download_file_patched.txt patches/gke_download_dir_released.txt \
     patches/gke_download_dir_patched.txt patches/gke_dind_download_released.txt \
     patches/gke_dind_download_patched.txt /opt/patches/
RUN /opt/uv-tools/harbor/bin/python /opt/patches/gke_binary_tar.py \
    "$(/opt/uv-tools/harbor/bin/python -c 'from harbor.environments import gke; print(gke.__file__)')"

COPY patches/gke_upload_wait.py patches/gke_upload_file_released.txt \
     patches/gke_upload_file_patched.txt patches/gke_upload_dir_released.txt \
     patches/gke_upload_dir_patched.txt patches/gke_tar_extract_to_pod_released.txt \
     patches/gke_tar_extract_to_pod_patched.txt patches/gke_tar_upload_dir_released.txt \
     patches/gke_tar_upload_dir_patched.txt /opt/patches/
RUN /opt/uv-tools/harbor/bin/python /opt/patches/gke_upload_wait.py \
    "$(/opt/uv-tools/harbor/bin/python -c 'from harbor.environments import gke; print(gke.__file__)')"

COPY patches/acp_runner_pin.py /opt/patches/
RUN /opt/uv-tools/harbor/bin/python /opt/patches/acp_runner_pin.py \
    "$(/opt/uv-tools/harbor/bin/python -c 'from harbor.agents.installed import acp; print(acp.__file__)')"

# Every adapter `RUNTIMES` in `services/runs.py` points to must be listed, or its runs fail at
# import; `_shipped()` in `harbor/test_runtime_table.py` checks this.
COPY agents/__init__.py agents/agent_repo.py agents/halt.py agents/halt_on_cancel.py \
     agents/acp_runner_compat.py agents/prime_agent.py agents/acp_repo_agent.py \
     agents/atif_dump.py agents/gateway_model.py \
     agents/pi_package_agent.py agents/deepseek_harness_agent.py \
     agents/openhands_sdk_agent.py \
     agents/codex_agent.py agents/hermes_agent.py agents/openclaw_agent.py \
     agents/claude_code_agent.py agents/mini_swe_agent_agent.py agents/openhands_agent.py \
     agents/prebuilt_image.py agents/task_pod_owner.py agents/pod_ready_timeout.py \
     agents/bullseye_apt_snapshot.py agents/task_image_record.py agents/installed_version.py \
     agents/pod_exit_record.py \
     agents/automationbench_parity_agent.py agents/automationbench_agent.py \
     agents/browsecomp_plus_agent.py agents/browsecomp_plus_run_official.py \
     agents/terminus_2_agent.py \
     agents/fork_agent.py agents/fork_environment.py \
     agents/egress_policy.py agents/egress_network_policy.py \
     agents/kubernetes_environment.py \
     agents/detached_exec.py agents/agent_setup_error.py agents/static_tools.py \
     /opt/adapter/agents/
# Files the adapters upload into the task container.
COPY agents/browsecomp_plus_official /opt/adapter/agents/browsecomp_plus_official
COPY agents/pi_request_tools /opt/adapter/agents/pi_request_tools
COPY agents/hermes_request_tools /opt/adapter/agents/hermes_request_tools
COPY agents/request_tools /opt/adapter/agents/request_tools
# The fork engine package, imported by the fork and terminus-2 adapters. `_shipped()` does not
# see it because it lives outside `harbor/`.
COPY --from=fork . /opt/adapter/studio/fork
# The progress plugin also applies the GKE patches in `agents/`, so they cover harbor's
# built-in agents, which never import an adapter module.
COPY trace_id.py spans.py span_sources.py timing.py start_environment.py agent_messages.py /opt/adapter/
COPY plugins/__init__.py plugins/progress.py plugins/gcs_upload.py /opt/adapter/plugins/
ENV PYTHONPATH=/opt/adapter

COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# agent-studio's JobRequest.command replaces this when it starts the Job.
ENTRYPOINT ["/entrypoint.sh"]
