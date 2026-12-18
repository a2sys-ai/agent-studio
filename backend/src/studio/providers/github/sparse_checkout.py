"""Fetch part of a commit's files with git, without REST API calls and their hourly rate limit.

Only the commit's tree is fetched without blobs (`--filter=blob:none`), and checkout then fetches
the blobs of files matching the sparse-checkout patterns in one go.
"""

import asyncio
import os
import signal
import tempfile
from base64 import b64encode
from collections.abc import Sequence
from pathlib import Path

from studio.providers.github.repos import GitHubError

GIT_URL = "https://github.com/{repo}.git"
# How much of a failed git command's stderr goes into the error.
STDERR_CHARS = 500
# Time limit for one git command. A connection that stalls without closing would stop the whole
# sync loop, so it is cut off.
GIT_SECONDS = 300


async def read_commit_files(
    repo: str, ref: str, patterns: Sequence[str], token: str | None
) -> dict[str, bytes]:
    """Contents of files at ref matching the sparse-checkout patterns (non-cone), keyed by path
    from the repository root. ref is a commit sha or a name GitHub accepts (`HEAD`). Contents are
    raw bytes; callers interpret each file. Symlinks are left out. GitHubError when one git command
    exceeds `GIT_SECONDS`."""
    env = _env(token)
    with tempfile.TemporaryDirectory() as work:
        url = GIT_URL.format(repo=repo)
        await _git(work, env, "init", "-q")
        # ref comes from registry.json. `--` ends the options so a ref starting with `-` is not one.
        fetch = ("fetch", "-q", "--depth", "1", "--filter=blob:none", "--", url, ref)
        await _git(work, env, *fetch)
        await _git(work, env, "sparse-checkout", "set", "--no-cone", "--stdin", stdin=patterns)
        await _git(work, env, "checkout", "-q", "FETCH_HEAD")
        root = Path(work)
        # Symlinks are skipped. `is_file` follows symlinks, so a task.toml symlink in the repository
        # would read a server file outside the checkout folder.
        return {
            str(file.relative_to(root)): file.read_bytes()
            for file in root.rglob("*")
            if file.is_file()
            and not file.is_symlink()
            and file.relative_to(root).parts[0] != ".git"
        }


async def resolve_head(repo: str, token: str | None) -> str:
    """Commit sha at the head of the default branch."""
    with tempfile.TemporaryDirectory() as work:
        out = await _git(work, _env(token), "ls-remote", GIT_URL.format(repo=repo), "HEAD")
    sha = out.decode().partition("\t")[0]
    if not sha:
        raise GitHubError(f"{repo} has no HEAD")
    return sha


def _env(token: str | None) -> dict[str, str]:
    # Called inside a git hook, variables like GIT_DIR are already set and git would touch that
    # repository instead of the temporary folder.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    if token:
        # A token on the command line shows in the process list; config passed by environment does
        # not.
        basic = b64encode(f"x-access-token:{token}".encode()).decode()
        env |= {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.extraHeader",
            "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
        }
    return env


async def _git(
    cwd: str, env: dict[str, str], *args: str, stdin: Sequence[str] | None = None
) -> bytes:
    process = await asyncio.create_subprocess_exec(
        "git",
        *args,
        cwd=cwd,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        # fetch spawns a child (`git remote-https`). Killing only git leaves the child holding
        # stderr so `process.wait()` never returns, so the whole group is killed.
        start_new_session=True,
    )
    try:
        out, err = await asyncio.wait_for(
            process.communicate("\n".join(stdin or []).encode()), GIT_SECONDS
        )
    except TimeoutError:
        raise GitHubError(f"git {args[0]} took longer than {GIT_SECONDS}s") from None
    finally:
        # Leaving through the time limit or a cancel on app shutdown would leave git running.
        if process.returncode is None:
            os.killpg(process.pid, signal.SIGKILL)
            await process.wait()
    if process.returncode != 0:
        detail = err.decode(errors="replace").strip()[:STDERR_CHARS]
        raise GitHubError(f"git {args[0]} failed: {detail}")
    return out
