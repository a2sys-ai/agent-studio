#!/bin/sh
# Checks how deploy/compose/compose.yaml wires the install, from `docker compose config`:
# which services start, in which order, how the keys and the GitHub token reach the server, and
# what STUDIO_RUNS=k3s adds for Runs.
# Needs docker compose (no daemon) and python3. Run: sh .github/scripts/test_compose_config.sh
set -eu
file=$(cd "$(dirname "$0")/../../deploy/compose" && pwd)/compose.yaml
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# config <name> [VAR=value ...]: the configuration with only these variables set, not
# a deploy/compose/.env someone keeps locally. `--services` lists what `up` starts;
# the JSON of some Compose versions also holds services whose profile is off.
config() {
  name=$1
  shift
  env -u DATABASE_URL -u SESSION_SECRET -u ENCRYPTION_KEY -u GIT_SHA -u GITHUB_TOKEN -u STUDIO_RUNS -u STUDIO_TASK_BUILDS -u ALLOWED_PRIVATE_LLM_HOSTS -u ISSUE_REPORT_URL -u VERIFIER_API_KEY -u VERIFIER_BASE_URL -u VERIFIER_MODEL "$@" \
    docker compose -f "$file" --env-file /dev/null config --format json >"$work/$name.json"
  env -u DATABASE_URL -u SESSION_SECRET -u ENCRYPTION_KEY -u GIT_SHA -u GITHUB_TOKEN -u STUDIO_RUNS -u STUDIO_TASK_BUILDS -u ALLOWED_PRIVATE_LLM_HOSTS -u ISSUE_REPORT_URL -u VERIFIER_API_KEY -u VERIFIER_BASE_URL -u VERIFIER_MODEL "$@" \
    docker compose -f "$file" --env-file /dev/null config --services | sort >"$work/$name.services"
}
config bundled
config external DATABASE_URL=postgresql+asyncpg://u:p@db.example.com/studio GIT_SHA=abc1234
config token GITHUB_TOKEN=ghp_test0123456789
config runs STUDIO_RUNS=k3s
config nobuilds STUDIO_RUNS=k3s STUDIO_TASK_BUILDS=off
config hosts ALLOWED_PRIVATE_LLM_HOSTS=gw.internal,10.0.0.0/24
config reporturl ISSUE_REPORT_URL=https://support.example.com/new
config noreport ISSUE_REPORT_URL=
config verifier VERIFIER_API_KEY=sk-judge-test VERIFIER_BASE_URL=https://judge.example.com/v1 VERIFIER_MODEL=openai/judge
# deploy/compose/.env is where people set it, so it must reach the server from an env file too.
printf 'ISSUE_REPORT_URL=https://support.example.com/from-env-file\n' >"$work/report.env"
env -u DATABASE_URL -u SESSION_SECRET -u ENCRYPTION_KEY -u GIT_SHA -u GITHUB_TOKEN -u STUDIO_RUNS -u STUDIO_TASK_BUILDS -u ALLOWED_PRIVATE_LLM_HOSTS -u ISSUE_REPORT_URL -u VERIFIER_API_KEY -u VERIFIER_BASE_URL -u VERIFIER_MODEL \
  docker compose -f "$file" --env-file "$work/report.env" config --format json >"$work/reportenvfile.json"

python3 - "$work" <<'EOF'
import json
import posixpath
import sys

work = sys.argv[1]
bundled = json.load(open(f"{work}/bundled.json"))["services"]
external = json.load(open(f"{work}/external.json"))["services"]
bundled_started = open(f"{work}/bundled.services").read().split()
token = json.load(open(f"{work}/token.json"))["services"]
external_started = open(f"{work}/external.services").read().split()
runs = json.load(open(f"{work}/runs.json"))["services"]
nobuilds = json.load(open(f"{work}/nobuilds.json"))["services"]
runs_started = open(f"{work}/runs.services").read().split()
hosts = json.load(open(f"{work}/hosts.json"))["services"]
reporturl = json.load(open(f"{work}/reporturl.json"))["services"]
noreport = json.load(open(f"{work}/noreport.json"))["services"]
verifier = json.load(open(f"{work}/verifier.json"))["services"]
failures = 0


def check(name, passed):
    global failures
    print(("ok   " if passed else "FAIL ") + name)
    failures += not passed


def condition(services, service, dependency):
    return services[service].get("depends_on", {}).get(dependency, {}).get("condition")


def mounts(service, services=None):
    services = bundled if services is None else services
    return {(m["source"].rsplit("/", 1)[-1], m["target"]) for m in services[service].get("volumes", [])}


def under(path, directory):
    path, directory = posixpath.normpath(path), posixpath.normpath(directory)
    return posixpath.commonpath([path, directory]) == directory


# The server settings a Run needs on k3s.
RUN_SETTINGS = (
    "HARBOR_ENVIRONMENT",
    "HARBOR_JOB_IMAGE",
    "K8S_JOB_SERVICE_ACCOUNT",
    "K8S_NAMESPACE",
    "HARBOR_TASK_NAMESPACE",
    "HARBOR_AGENT",
    "HARBOR_RESULTS_URI",
    "AGENT_TRACE_URI",
    "K8S_JOB_STORAGE_CLAIM",
    "K8S_JOB_STORAGE_MOUNT_PATH",
    "KUBECONFIG",
)


check("bundled install runs keys, postgres, migrate and server", bundled_started == ["keys", "migrate", "postgres", "server"])
check("DATABASE_URL leaves the bundled postgres out", external_started == ["keys", "migrate", "server"])
check(
    "DATABASE_URL reaches migrate and server",
    all(external[s]["environment"]["DATABASE_URL"].endswith("@db.example.com/studio") for s in ("migrate", "server")),
)
check(
    "bundled database address is asyncpg on the postgres service",
    bundled["server"]["environment"]["DATABASE_URL"].startswith("postgresql+asyncpg://studio:")
    and "@postgres:5432/" in bundled["server"]["environment"]["DATABASE_URL"],
)
check("postgres is major version 17", bundled["postgres"]["image"].split(":")[1].split(".")[0] == "17")
check("postgres keeps its data in a named volume", ("postgres-data", "/var/lib/postgresql/data") in mounts("postgres"))
check("server starts after migrate succeeded", condition(bundled, "server", "migrate") == "service_completed_successfully")
check("migrate runs after keys succeeded", condition(bundled, "migrate", "keys") == "service_completed_successfully")
check("migrate waits for a healthy postgres", condition(bundled, "migrate", "postgres") == "service_healthy")
check(
    "migrate does not require postgres, for an external database",
    bundled["migrate"]["depends_on"]["postgres"].get("required") is False,
)
check(
    "migrate applies the migrations",
    bundled["migrate"]["command"] == ["alembic", "-c", "/app/backend/alembic.ini", "upgrade", "head"],
)
for service in ("migrate", "server"):
    check(f"{service} runs through studio-env", bundled[service]["entrypoint"] == ["sh", "/usr/local/bin/studio-env"])
    check(f"{service} reads the keys volume", ("keys", "/keys") in mounts(service))
    environment = bundled[service]["environment"]
    check(f"{service} runs as a deployed environment", environment["ENV"] == "production")
    check(
        f"{service} gets no empty key variables, which would hide the stored keys",
        all(environment.get(name) is None for name in ("SESSION_SECRET", "ENCRYPTION_KEY")),
    )
check("keys writes to the keys volume", ("keys", "/keys") in mounts("keys"))
check("server has a health check on /healthz", "/healthz" in " ".join(bundled["server"]["healthcheck"]["test"]))
check("server builds from the root Dockerfile", bundled["server"]["build"]["dockerfile"] == "Dockerfile")
check("server image gets the commit as GIT_SHA, unknown by default", bundled["server"]["build"]["args"]["GIT_SHA"] == "unknown")
check("GIT_SHA from the shell reaches the build", external["server"]["build"]["args"]["GIT_SHA"] == "abc1234")
check(
    "GITHUB_TOKEN reaches the server once",
    list(token["server"]["environment"].values()).count("ghp_test0123456789") == 1
    and token["server"]["environment"].get("GITHUB_TOKEN") == "ghp_test0123456789",
)
check(
    "GITHUB_TOKEN reaches no other service",
    all("ghp_test0123456789" not in json.dumps(token[s]) for s in token if s != "server"),
)
check(
    "the verifier settings reach the server",
    {name: verifier["server"]["environment"].get(name) for name in ("VERIFIER_API_KEY", "VERIFIER_BASE_URL", "VERIFIER_MODEL")}
    == {"VERIFIER_API_KEY": "sk-judge-test", "VERIFIER_BASE_URL": "https://judge.example.com/v1", "VERIFIER_MODEL": "openai/judge"},
)
check(
    "the verifier key reaches no other service",
    all("sk-judge-test" not in json.dumps(verifier[s]) for s in verifier if s != "server"),
)
check("server gets an empty GITHUB_TOKEN when none is set", not bundled["server"]["environment"].get("GITHUB_TOKEN"))
check("server keeps the shared settings next to GITHUB_TOKEN", token["server"]["environment"]["ENV"] == "production")

# Runs off (STUDIO_RUNS empty): nothing is added.
check("Runs are off by default: no k3s service", "k3s" not in bundled_started)
check(
    "server gets no Run settings when Runs are off",
    not any(name in bundled["server"]["environment"] for name in RUN_SETTINGS),
)

# Runs on (STUDIO_RUNS=k3s).
env = runs["server"]["environment"]
k3s = runs.get("k3s", {})
runner = runs.get("runner-image", {})
init = runs.get("runs-init", {})
image, _, k3s_tag = k3s.get("image", "").rpartition(":")
mount_path = env.get("K8S_JOB_STORAGE_MOUNT_PATH", "")
claim_volume = {m["target"]: m["source"] for m in runs["server"].get("volumes", [])}.get(mount_path)
check(
    "STUDIO_RUNS=k3s adds k3s, runner-image and runs-init",
    runs_started == ["k3s", "keys", "migrate", "postgres", "runner-image", "runs-init", "server"],
)
check("k3s image has a tag that is not latest", bool(image) and k3s_tag not in ("", "latest") and "/" not in k3s_tag)
check("k3s runs privileged", k3s.get("privileged") is True)
check("k3s puts the service name in its certificate", "--tls-san=k3s" in " ".join(k3s.get("command", [])))
check("server has every Run setting", all(env.get(name) for name in RUN_SETTINGS))
check("server runs Runs on Kubernetes", env.get("HARBOR_ENVIRONMENT") == "kubernetes")
check("K8S_NAMESPACE and HARBOR_TASK_NAMESPACE are the same", env.get("K8S_NAMESPACE") == env.get("HARBOR_TASK_NAMESPACE"))
check("HARBOR_AGENT is the terminus-2 adapter", env.get("HARBOR_AGENT") == "agents.terminus_2_agent:Terminus2Agent")
job_image = env.get("HARBOR_JOB_IMAGE", "")
name, _, tag = job_image.rpartition(":")
check("HARBOR_JOB_IMAGE has a tag that is not latest", bool(name) and tag not in ("", "latest") and "/" not in tag)
check("runner-image builds the HARBOR_JOB_IMAGE image", runner.get("image") == job_image)
build = runner.get("build", {})
check(
    "runner-image builds harbor/Dockerfile without gcloud, with the fork context",
    build.get("context", "").rstrip("/").endswith("/harbor")
    and build.get("dockerfile") == "Dockerfile"
    and build.get("args", {}).get("GCLOUD") == "false"
    and build.get("additional_contexts", {}).get("fork", "").rstrip("/").endswith("/backend/src/studio/fork"),
)
check("K8S_JOB_STORAGE_MOUNT_PATH is absolute", mount_path.startswith("/"))
for uri in ("HARBOR_RESULTS_URI", "AGENT_TRACE_URI"):
    value = env.get(uri, "")
    check(
        f"{uri} is a file:// path under K8S_JOB_STORAGE_MOUNT_PATH",
        value.startswith("file:///") and bool(mount_path) and under(value.removeprefix("file://"), mount_path),
    )
check(
    "k3s and server mount the same volume at K8S_JOB_STORAGE_MOUNT_PATH",
    claim_volume is not None
    and "k3s" in runs
    and (claim_volume, mount_path) in mounts("k3s", runs)
    and (claim_volume, mount_path) in mounts("server", runs),
)
check("the results volume is a named volume of the project", claim_volume in json.load(open(f"{work}/runs.json")).get("volumes", {}))
# Tasks without a declared image: runners build them with BuildKit and push to a registry on the node
# IP (init-k3s.sh), which containerd pulls from over HTTP (k3s-registries.yaml).
build_registry = env.get("HARBOR_TASK_BUILD_REGISTRY", "")
node_ip = next((w.split("=", 1)[1] for w in " ".join(k3s.get("command", [])).split() if w.startswith("--node-ip=")), "")
registries = {m["target"]: m["source"] for m in k3s.get("volumes", [])}.get("/etc/rancher/k3s/registries.yaml")
registries_text = open(registries).read() if registries else ""
check(
    "server passes the task image builder and registry to runners",
    env.get("HARBOR_TASK_BUILDKIT_ADDRESS", "").startswith("tcp://") and bool(build_registry),
)
check("the task image registry listens on the k3s node IP", bool(node_ip) and build_registry.split(":")[0] == node_ip)
check(
    "k3s pulls from HARBOR_TASK_BUILD_REGISTRY over HTTP",
    f'"{build_registry}":' in registries_text and f'"http://{build_registry}"' in registries_text,
)
BUILDER = ("HARBOR_TASK_BUILDKIT_ADDRESS", "HARBOR_TASK_BUILD_REGISTRY")
check(
    "runs-init gets the server's task image builder settings, which decide whether it applies the builder",
    all(init.get("environment", {}).get(name) == env.get(name) for name in BUILDER),
)
check(
    "STUDIO_TASK_BUILDS=off gives the server and runs-init no task image builder",
    all(nobuilds[service].get("environment", {}).get(name) == "" for service in ("server", "runs-init") for name in BUILDER),
)
check("k3s keeps built task images in the task-images volume", ("task-images", "/var/lib/agent-studio/task-images") in mounts("k3s", runs))
kubeconfig_dir = posixpath.dirname(env.get("KUBECONFIG", ""))
writer = {m["target"]: m["source"] for m in init.get("volumes", [])}.get(kubeconfig_dir)
check(
    "server reads KUBECONFIG from the volume runs-init writes it to",
    writer is not None and (writer, kubeconfig_dir) in mounts("server", runs),
)
check(
    "runs-init creates the objects under the server's names",
    bool(init) and all(init.get("environment", {}).get(name) == env.get(name) for name in RUN_SETTINGS),
)
check("server starts after runs-init succeeded", condition(runs, "server", "runs-init") == "service_completed_successfully")
check("server still starts after migrate succeeded", condition(runs, "server", "migrate") == "service_completed_successfully")
check("runs-init waits for a healthy k3s", (condition(runs, "runs-init", "k3s") if init else None) == "service_healthy")
check(
    "runs-init waits for the runner image",
    (condition(runs, "runs-init", "runner-image") if init else None) == "service_completed_successfully",
)
check("k3s has a health check", bool(k3s.get("healthcheck", {}).get("test")))
check(
    "ALLOWED_PRIVATE_LLM_HOSTS reaches the server as one value",
    hosts["server"]["environment"].get("ALLOWED_PRIVATE_LLM_HOSTS") == "gw.internal,10.0.0.0/24",
)
check(
    "server gets an empty ALLOWED_PRIVATE_LLM_HOSTS when none is set",
    bundled["server"]["environment"].get("ALLOWED_PRIVATE_LLM_HOSTS") == "",
)
check(
    "the server keeps its own ISSUE_REPORT_URL default when none is set",
    bundled["server"]["environment"].get("ISSUE_REPORT_URL") is None,
)
check(
    "ISSUE_REPORT_URL reaches the server",
    reporturl["server"]["environment"].get("ISSUE_REPORT_URL") == "https://support.example.com/new",
)
check(
    "ISSUE_REPORT_URL set in an env file reaches the server",
    json.load(open(f"{work}/reportenvfile.json"))["services"]["server"]["environment"].get("ISSUE_REPORT_URL")
    == "https://support.example.com/from-env-file",
)
check(
    "an empty ISSUE_REPORT_URL reaches the server as empty, which hides Report an issue",
    noreport["server"]["environment"].get("ISSUE_REPORT_URL") == "",
)

sys.exit(1 if failures else 0)
EOF
