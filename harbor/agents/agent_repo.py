"""Shared steps for fetching an agent repo in the Job pod and preparing it for the task container.

The repo is cloned here and uploaded because the task container has neither git nor
credentials. Clones use the process's `GIT_CONFIG_*` insteadOf rules the backend sets.
"""

from __future__ import annotations

import shlex
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path

import start_environment
from timing import measure

# Must not overlap the task's working directory, or the agent's source would mix into the graded
# file tree.
DEFAULT_AGENT_DIR = "/opt/agent"

# The name `uv init` creates, so an unconfigured repo runs.
AGENT_ENTRY = "main.py"

_CHECKOUTS: dict[tuple[str, str | None], tuple[Path, str]] = {}


def agent_root(subdir: str) -> str:
    """Absolute path in the container of the agent package inside the uploaded repo.

    The whole monorepo is uploaded, since the package can refer to sibling paths.
    """
    return f"{DEFAULT_AGENT_DIR}/{subdir}" if subdir else DEFAULT_AGENT_DIR


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    """Fail right away rather than upload an empty directory."""
    try:
        return subprocess.run(["git", *args], check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as exc:
        # `CalledProcessError` drops stderr, so add it to the message. This relies on git not
        # printing credentials in the URLs it reports after an insteadOf rewrite.
        raise RuntimeError(f"git {' '.join(args)} failed: {exc.stderr.strip()}") from exc


def materialize(source: str, ref: str | None) -> tuple[Path, str]:
    """Materialize the repo work tree as a local path in the Job pod, with its checked-out commit.

    A local path is used as is with an empty commit; a git URL is cloned once per (`source`,
    `ref`) per process and shared read-only. No lock is needed because this never awaits.
    """
    local = Path(source)
    if local.is_dir():
        return local, ""

    key = (source, ref)
    if key in _CHECKOUTS:
        return _CHECKOUTS[key]

    target = Path(tempfile.mkdtemp(prefix="agent-repo-"))
    try:
        # No `--depth 1`: a shallow clone may not contain the requested commit.
        with measure("source_clone", source_id=target.name):
            _git("clone", "--filter=blob:none", source, str(target))
        if ref:
            # `checkout` handles a sha, branch or tag alike; `clone --branch` rejects a sha.
            with measure("source_checkout", source_id=target.name):
                _git("-C", str(target), "checkout", "--detach", ref)
        head = _git("-C", str(target), "rev-parse", "HEAD").stdout.strip()
        # The agent repo's `.git` would mix into the graded tree.
        shutil.rmtree(target / ".git", ignore_errors=True)
    except BaseException:
        # Failures are retried per trial, so a bad ref must not leave a checkout each time.
        shutil.rmtree(target, ignore_errors=True)
        raise
    _CHECKOUTS[key] = (target, head)
    return target, head


def record_commit(logs_dir: Path, head: str) -> str:
    """Record the fetched commit in the trial's start environment record, for fork to read.

    Returns the failure reason, or an empty string. `logs_dir`'s parent is the trial directory.
    """
    entry = start_environment.agent_entry(
        start_environment.COMMIT, head or None, "로컬 작업트리: 커밋이 없다"
    )
    return start_environment.update(Path(logs_dir).parent, {start_environment.AGENT: entry})


def declared_scripts(pyproject: Path) -> tuple[list[str], str, bool]:
    """The repo's declared console script names, project name, and whether the project installs.

    Whether it installs comes from `[tool.uv] package` when set, otherwise from the presence of
    `[build-system]`. A project that does not install gets no console scripts in the environment.
    """
    if not pyproject.is_file():
        return [], "", False
    config = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    project = config.get("project", {})
    packaged = config.get("tool", {}).get("uv", {}).get("package")
    if packaged is None:
        packaged = "build-system" in config
    return sorted(project.get("scripts", {})), project.get("name", ""), bool(packaged)


def resolve_entry(repo: Path, subdir: str, entry_file: str, root: str) -> str:
    """The entry point the launcher calls: the repo's `[project.scripts]` first, then `entry_file`
    as an absolute path.

    Raises when scripts are declared but the project does not install, or when several scripts
    exist and none is named after the project.
    """
    base = repo / subdir
    label = subdir or "."
    scripts, project_name, packaged = declared_scripts(base / "pyproject.toml")
    if scripts and not packaged:
        raise RuntimeError(
            f"{label} declares console scripts "
            f"({', '.join(scripts)}) but the project is not installed: uv skips a project "
            "without [build-system] or with [tool.uv] package = false, so the script never "
            "lands in the environment"
        )
    if len(scripts) > 1:
        if project_name in scripts:
            return project_name
        raise RuntimeError(
            f"{label} declares {len(scripts)} console scripts "
            f"({', '.join(scripts)}) and none matches the project name {project_name!r}: "
            "cannot tell which one starts the agent"
        )
    if scripts:
        return scripts[0]
    if not (base / entry_file).is_file():
        raise RuntimeError(
            f"{label} has neither [project.scripts] nor {entry_file}: nothing to run"
        )
    return f"{root}/{entry_file}"


# Pinned so reruns do not depend on that day's release; outside PATH so the graded task sees no
# extra commands.
UV_VERSION = "0.11.26"
UV_DIR = "/opt/agent-uv"


def own_command(user: str | int | None) -> str:
    """A command that gives the uploaded repo to the agent user. Must run as root.

    `upload_dir` creates the target as root, but the agent user writes `.venv` or `node_modules`
    into it. No group is given, since one of the same name may not exist.
    """
    owner = shlex.quote(str(user or "root"))
    return f"chown -R {owner} {shlex.quote(DEFAULT_AGENT_DIR)}"


def uv_command() -> str:
    """A command that installs uv. Must run as root, since it installs under `/opt`.

    The caller installs `curl` first with harbor's helper.
    """
    return f"""set -eu
export UV_INSTALL_DIR={UV_DIR}
curl -LsSf https://astral.sh/uv/{UV_VERSION}/install.sh | sh
"""


def sync_command(root: str) -> str:
    """A command that installs the uploaded repo's dependencies in place. Runs as the agent user.

    The venv path is set for this command only, so the task's own `uv sync` does not pick it up.
    """
    quoted = shlex.quote(root)
    return f"UV_PROJECT_ENVIRONMENT={quoted}/.venv {UV_DIR}/uv sync --project {quoted}"


def run_command(root: str, entry: str, *args: str) -> str:
    """A command that calls the synced venv's entry point, as `resolve_entry` returned it.

    Not `uv run`, whose `PATH` change would make the agent's `python` the venv, not the task's.
    """
    venv = f"{root}/.venv"
    target = [f"{venv}/bin/python", entry] if entry.startswith("/") else [f"{venv}/bin/{entry}"]
    return shlex.join([*target, *args])
