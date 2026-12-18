"""Checks the version ranges of run options against the CLI `--help`.

Installs the CLI at both ends of each `test` option's version range in `RUNTIMES` and looks for
the flag in `--help`.

    cd backend && uv run python ../harbor/test_option_versions.py           # both ends of the range
    cd backend && uv run python ../harbor/test_option_versions.py --latest  # current latest version

`--latest` fails when a flag disappears from the latest version. It downloads packages, so it
needs network, npm and uv, and is not part of `make test`.
"""

import json
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "src"))

from studio.services.runs import (  # noqa: E402
    OPTIONS_CHECKED_VERSIONS,
    RUNTIMES,
    _version_key,
)


@dataclass(frozen=True)
class Cli:
    """How to install a runtime's CLI and the command that prints its help."""

    kind: str  # npm, pip, or git (installs a tag)
    package: str
    help: tuple[str, ...]


# hermes installs a version tag of its repository, not a PyPI package (harbor 0.25.0).
CLIS = {
    "claude-code": Cli("npm", "@anthropic-ai/claude-code", ("claude", "--help")),
    "openclaw": Cli("npm", "openclaw", ("openclaw", "agent", "--help")),
    "pi": Cli("npm", "@mariozechner/pi-coding-agent", ("pi", "--help")),
    "mini-swe-agent": Cli("pip", "mini-swe-agent", ("mini", "--help")),
    "hermes": Cli(
        "git", "https://github.com/NousResearch/hermes-agent", ("hermes", "chat", "--help")
    ),
}

# From `options_model` of each harbor 0.25.0 adapter.
FLAGS = {
    ("claude-code", "reasoning_effort"): "--effort",
    ("claude-code", "max_budget_usd"): "--max-budget-usd",
    ("claude-code", "fallback_model"): "--fallback-model",
    ("claude-code", "append_system_prompt"): "--append-system-prompt",
    ("claude-code", "allowed_tools"): "--allowedTools",
    ("claude-code", "disallowed_tools"): "--disallowedTools",
    ("openclaw", "reasoning_effort"): "--thinking",
    ("pi", "reasoning_effort"): "--thinking",
    ("mini-swe-agent", "cost_limit"): "--cost-limit",
    ("hermes", "max_turns"): "--max-turns",
    ("hermes", "toolsets"): "--toolsets",
}


def latest(cli: Cli) -> str:
    """Current latest version in the package registry."""
    if cli.kind == "npm":
        return subprocess.check_output(["npm", "view", cli.package, "version"], text=True).strip()
    if cli.kind == "git":
        refs = subprocess.check_output(["git", "ls-remote", "--tags", cli.package], text=True)
        tags = {line.rsplit("/", 1)[1] for line in refs.splitlines()}
        # Date-shaped tags (`v2026.9.24`) also exist, so only version-shaped ones (`v0.23.3`) count.
        plain = [t for t in tags if re.fullmatch(r"v\d{1,3}\.\d+\.\d+", t)]
        return max(plain, key=_version_key)
    out = subprocess.check_output(["pip", "index", "versions", cli.package], text=True)
    return out.split("(", 1)[1].split(")", 1)[0]


def help_text(cli: Cli, version: str) -> str:
    """Installs that version in a temp folder and returns its help."""
    with tempfile.TemporaryDirectory() as tmp:
        if cli.kind == "npm":
            subprocess.run(
                ["npm", "install", "--prefix", tmp, "--ignore-scripts", f"{cli.package}@{version}"],
                check=True,
                capture_output=True,
            )
            command = [str(Path(tmp, "node_modules", ".bin", cli.help[0])), *cli.help[1:]]
        else:
            subprocess.run(["uv", "venv", "-q", f"{tmp}/venv"], check=True, capture_output=True)
            subprocess.run(
                [
                    "uv",
                    "pip",
                    "install",
                    "-q",
                    "--python",
                    f"{tmp}/venv/bin/python",
                    (
                        f"git+{cli.package}@v{version.lstrip('v')}"
                        if cli.kind == "git"
                        else f"{cli.package}=={version}"
                    ),
                ],
                check=True,
                capture_output=True,
            )
            command = [f"{tmp}/venv/bin/{cli.help[0]}", *cli.help[1:]]
        done = subprocess.run(command, capture_output=True, text=True, timeout=120)
        return done.stdout + done.stderr


def checks(use_latest: bool) -> list[tuple[str, str, str, str]]:
    """List of (runtime, option, flag, version)."""
    out = []
    for name, runtime in RUNTIMES.items():
        for option in runtime.options:
            flag = FLAGS.get((name, option.name))
            if option.checked_by != "test" or option.since is None or flag is None:
                continue
            if use_latest:
                versions = [latest(CLIS[name])]
            else:
                versions = [option.since, option.until or OPTIONS_CHECKED_VERSIONS[name]]
            out += [(name, option.name, flag, v) for v in dict.fromkeys(versions)]
    return out


def main() -> int:
    use_latest = "--latest" in sys.argv
    failures = []
    helps: dict[tuple[str, str], str] = {}
    for name, option, flag, version in checks(use_latest):
        key = (name, version)
        if key not in helps:
            try:
                helps[key] = help_text(CLIS[name], version)
            except (subprocess.SubprocessError, OSError) as exc:
                failures.append({"runtime": name, "version": version, "error": str(exc)})
                helps[key] = ""
                continue
        # Match the whole flag name so a `--thinking` gone with only `--thinking-budget` left fails.
        if not re.search(rf"(?<![\w-]){re.escape(flag)}(?![\w-])", helps[key]):
            failures.append({"runtime": name, "option": option, "flag": flag, "version": version})
    for failure in failures:
        print("FAIL:", json.dumps(failure, ensure_ascii=False))
    if failures:
        return 1
    print(f"OK: {len(helps)}개 판의 --help 에 옵션 플래그가 있다")
    return 0


if __name__ == "__main__":
    sys.exit(main())
