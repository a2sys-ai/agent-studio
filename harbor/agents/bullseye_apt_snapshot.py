"""Temporary patch that pins the apt sources of two Debian 11 tasks to a snapshot from just before
end of support.

Delete this file and its install line in `plugins/progress.py` once terminal-bench 2.1 ships fixed
versions (https://github.com/harbor-framework/terminal-bench-2-1/issues/233); new digests miss
`TARGETS` anyway.

`qemu-startup` and `qemu-alpine-ssh` install curl with apt while grading, and since Debian 11's
end of support the security pool returns 404. So before the agent starts, `deb` lines point at
`snapshot.debian.org` as of 2026-08-31 with `check-valid-until=no`, and `archive.debian.org` is
added at priority 400 as a fallback for snapshot's 503s.

Tasks are matched by org, name and digest from the cached task path. A failed rewrite ends the
trial, since grading would otherwise record 0.
"""

from __future__ import annotations

from pathlib import Path

from harbor.environments.gke import GKEEnvironment

# Digests the 2.1 leaderboard config's dataset ref (`sha256:7d7bdc1c...`) resolves to.
TARGETS = frozenset(
    {
        (
            "terminal-bench",
            "qemu-startup",
            "8e58263747da7dc688ad470688fb72825c4ba2c1c40443fa0f52963645bbd999",
        ),
        (
            "terminal-bench",
            "qemu-alpine-ssh",
            "60b7050b0e0aa51641208cf65766743d340e59575db2c4d2f8628240846c2a28",
        ),
    }
)

SOURCES_LIST = "/etc/apt/sources.list"

# Snapshot at Debian 11's end of support, where the pool is still intact.
SNAPSHOT = "http://snapshot.debian.org/archive/{archive}/20260831T000000Z"

ARCHIVE = "http://archive.debian.org/{archive}"

FALLBACK_LIST = "/etc/apt/sources.list.d/archive-fallback.list"

PREFERENCES = "/etc/apt/preferences.d/archive-fallback.pref"

_ORIGINAL_START = GKEEnvironment.start


def rewrite_command(
    path: str, fallback: str = FALLBACK_LIST, preferences: str = PREFERENCES
) -> str:
    """A command that points `path`'s `deb.debian.org` lines at snapshot and writes archive lines
    to `fallback`.

    Idempotent, and exits non-zero unless the result is complete. No `sed -i`, for non-GNU sed.
    """
    pinned = "deb [check-valid-until=no]"
    pinned_re = "deb \\[check-valid-until=no\\]"
    snapshot_line = f"^{pinned_re} http://snapshot.debian.org/"
    archive_line = f"^{pinned_re} http://archive.debian.org/"
    to_snapshot = []
    to_archive = []
    for archive in ("debian", "debian-security"):
        snapshot = SNAPSHOT.format(archive=archive)
        to_snapshot.append(f"-e 's|^deb http://deb.debian.org/{archive} |{pinned} {snapshot} |'")
        to_archive.append(
            f"-e 's|^{pinned_re} {snapshot} |{pinned} {ARCHIVE.format(archive=archive)} |p'"
        )
    return (
        f"sed {' '.join(to_snapshot)} {path} > {path}.snapshot"
        f" && cat {path}.snapshot > {path} && rm {path}.snapshot"
        f" && sed -n {' '.join(to_archive)} {path} > {fallback}"
        f" && printf '%s\\n' 'Package: *' 'Pin: origin \"archive.debian.org\"'"
        f" 'Pin-Priority: 400' > {preferences}"
        f" && grep -q '{snapshot_line}' {path}"
        f" && grep -q '{archive_line}' {fallback}"
        f" && ! grep -q '^deb http://deb.debian.org/' {path}"
        f" && grep -q '^Pin: origin \"archive.debian.org\"$' {preferences}"
    )


def _is_target(environment) -> bool:
    """Whether the environment runs a task in `TARGETS`.

    Only paths shaped `<org>/<name>/<digest>/environment` match.
    """
    parts = Path(environment.environment_dir).parts
    if len(parts) < 4 or parts[-1] != "environment":
        return False
    return (parts[-4], parts[-3], parts[-2]) in TARGETS


async def start(self, force_build: bool) -> None:
    """Start the pod, then point a target task's apt sources at snapshot."""
    await _ORIGINAL_START(self, force_build)
    await pin_sources(self)


async def pin_sources(environment) -> None:
    """Point apt sources at snapshot when the environment runs a target task."""
    if not _is_target(environment):
        return
    result = await environment.exec(rewrite_command(SOURCES_LIST))
    if result.return_code != 0:
        raise RuntimeError(
            "apt 저장소를 snapshot 과 archive 예비로 바꾸지 못했다 "
            f"(종료 코드 {result.return_code}): stdout={result.stdout!r} stderr={result.stderr!r}"
        )


def install() -> None:
    """Install the patch. Called when the progress plugin (`plugins/progress.py`) is imported."""
    GKEEnvironment.start = start
