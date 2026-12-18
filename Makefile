.PHONY: help licenses install install-backend install-frontend install-backend-ci install-frontend-ci lint lint-backend lint-frontend test test-backend test-frontend build dev dev-backend dev-frontend
.PHONY: test-scenarios test-fork test-harbor test-integration lint-harbor

.DEFAULT_GOAL := install

help: ## List the make targets
	@awk 'BEGIN {FS = ":.*## "} /^[a-z][a-z-]*:.*## / {printf "  %-20s %s\n", $$1, $$2}' $(MAKEFILE_LIST)

install: install-backend install-frontend ## Install backend and frontend dependencies, updating the lock files if needed
install-backend: ## Install backend dependencies with uv
	cd backend && uv sync
install-frontend: ## Install frontend dependencies with npm
	cd frontend && npm install
install-backend-ci: ## Install backend dependencies exactly as locked (CI)
	cd backend && uv sync --frozen
install-frontend-ci: ## Install frontend dependencies exactly as locked (CI)
	cd frontend && npm ci
lint: lint-backend lint-frontend ## Lint and format-check the backend and the frontend
lint-backend: ## Lint and format-check the backend with ruff
	cd backend && uv run ruff check . && uv run ruff format --check .
# harbor/ is outside backend/, so pin --config to lint it with the backend ruff rules.
lint-harbor: ## Lint and format-check harbor/ with the backend ruff rules
	cd backend && uv run ruff check --config pyproject.toml ../harbor \
	  && uv run ruff format --check --config pyproject.toml ../harbor
lint-frontend: ## Lint and format-check the frontend, including locale keys
	cd frontend && npm run lint && npm run format:check
test: test-backend test-frontend ## Run the backend and frontend unit tests
test-backend: ## Run the backend tests without Postgres or Kubernetes (ARGS= passes pytest options)
	cd backend && uv run pytest -m "not integration and not scenario" $(ARGS)
test-scenarios: ## Run the backend scenario tests against the Postgres in TEST_DATABASE_URL
	cd backend && uv run pytest tests/scenarios -m scenario -rxX $(ARGS)
# Needs a real Postgres and k8s; skips what it cannot reach, except a TEST_DATABASE_URL Postgres.
test-integration: ## Run the backend integration tests; skips what it cannot reach, but fails on an unreachable TEST_DATABASE_URL
	cd backend && uv run pytest -m integration tests/integration
test-fork: ## Run the fork engine tests
	cd backend && uv run --with harbor==0.25.0 --with mini-swe-agent==2.4.6 \
	  python -m pytest tests/unit/fork
# harbor is not a backend dependency, so pull it in with --with for these tests only.
test-harbor: ## Run the runner tests in harbor/
	@# run_tests.py imports litellm once and forks per script, saving seconds per script.
	cd backend && uv run --with harbor==0.25.0 python ../harbor/run_tests.py \
	  ../harbor/test_spans.py \
	  ../harbor/plugins/test_progress.py \
	  ../harbor/test_runtime_table.py \
	  ../harbor/test_runtime_samples.py \
	  ../harbor/agents/test_halt.py \
	  ../harbor/agents/test_halt_on_cancel.py \
	  ../harbor/agents/test_detached_exec.py \
	  ../harbor/agents/test_claude_code_agent.py \
	  ../harbor/agents/test_mini_swe_agent_agent.py \
	  ../harbor/agents/test_pi_package.py \
	  ../harbor/agents/test_deepseek_harness.py \
	  ../harbor/agents/test_acp_repo_agent.py \
	  ../harbor/agents/test_openhands_sdk.py \
	  ../harbor/agents/test_codex_agent.py \
	  ../harbor/agents/test_fork_agent.py \
	  ../harbor/agents/test_hermes_agent.py \
	  ../harbor/agents/test_openclaw_agent.py \
	  ../harbor/agents/test_request_tools.py \
	  ../harbor/agents/test_request_messages.py \
	  ../harbor/agents/test_openhands_agent.py \
	  ../harbor/agents/test_automationbench_parity_agent.py \
	  ../harbor/agents/test_browsecomp_plus_agent.py \
	  ../harbor/agents/test_terminus_2_agent.py \
	  ../harbor/agents/test_static_tools.py \
	  ../harbor/agents/test_prime_agent.py \
	  ../harbor/agents/test_installed_version.py \
	  ../harbor/patches/test_acp_runner_pin.py
	cd backend && uv run --with 'harbor[gke]==0.25.0' python ../harbor/run_tests.py \
	  ../harbor/test_span_sources.py \
	  ../harbor/plugins/test_progress_local.py \
	  ../harbor/agents/test_prebuilt_image.py \
	  ../harbor/agents/test_task_pod_owner.py \
	  ../harbor/agents/test_egress_policy.py \
	  ../harbor/agents/test_egress_network_policy.py \
	  ../harbor/agents/test_pod_ready_timeout.py \
	  ../harbor/agents/test_agent_setup_error.py \
	  ../harbor/agents/test_bullseye_apt_snapshot.py \
	  ../harbor/agents/test_task_image_record.py \
	  ../harbor/agents/test_pod_exit_record.py \
	  ../harbor/agents/test_kubernetes_environment.py \
	  ../harbor/patches/test_gke_binary_tar.py \
	  ../harbor/patches/test_gke_upload_wait.py
	cd backend && uv run --with google-cloud-storage==3.4.1 python ../harbor/plugins/test_gcs_upload.py
	cd backend && uv run python ../harbor/test_timing.py
	cd backend && uv run python ../harbor/test_trace_id.py
	cd backend && uv run python ../harbor/test_start_environment.py
	cd backend && uv run python ../harbor/test_agent_messages.py
	cd backend && uv run --with 'harbor[gke]==0.25.0' --with kubernetes==37.0.1 python ../harbor/patches/test_kubernetes_ws_buffer.py
	cd backend && uv run --with 'harbor[gke]==0.25.0' --with kubernetes==37.0.1 python ../harbor/patches/test_gke_tar_memory.py
	bash harbor/test_entrypoint.sh
test-frontend: ## Run the frontend tests with Vitest
	cd frontend && npm test
build: ## Build the frontend for production
	cd frontend && npm run build
dev: ## Run the backend (port 8000) and the frontend (port 5173) with reload
	$(MAKE) -j2 dev-backend dev-frontend
dev-backend: ## Run the backend on port 8000 with reload
	cd backend && uv run uvicorn studio.main:app --reload --port 8000
dev-frontend: ## Run the frontend dev server on port 5173
	cd frontend && npm run dev
licenses: ## Regenerate docs/third-party-licenses.md; fails if a license needs review
	cd backend && uv run python ../scripts/third_party_licenses.py
