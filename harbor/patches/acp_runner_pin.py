"""Pin the agent-client-protocol version installed into harbor's ACP runner venv. Runs once at
build time.

## Why

harbor 0.25.0 `agents/installed/acp_runner.py` starts with `from acp import ... text_block`, but
`AcpAgent._build_dependencies_command` installs `agent-client-protocol` into the runner venv
without a version. 1.0.0 has no `text_block`, so with that version the runner fails on import
and every ACP trial ends with `NonZeroAgentExitCodeError`.

## When to remove

Remove this file and its call in `Dockerfile` once the installed harbor's runner works with the
agent-client-protocol it installs. Upgrading harbor removes the anchor, so the build and the
test next to this file fail first.
"""

import sys
from pathlib import Path

REQUIREMENT = "agent-client-protocol==0.12.1"

# The trailing newline keeps this from matching a line that already has a version.
# `{runner_python}` is the upstream f-string placeholder, copied literally.
RELEASED = "pip install --python {runner_python} agent-client-protocol\n"
PATCHED = f"pip install --python {{runner_python}} {REQUIREMENT}\n"

MISMATCH = (
    "[acp-runner-pin] harbor 판이 바뀌었다. 상류 러너가 까는 판과 맞으면 이 패치와 Dockerfile "
    "호출을 지우고, 아니면 앵커를 새 판에 맞춘다."
)


def apply(path: Path) -> int:
    source = path.read_text()
    if PATCHED in source and RELEASED not in source:
        print(f"[acp-runner-pin] 이미 적용됨: {path}")
        return 0
    found = source.count(RELEASED)
    if found != 1:
        print(f"[acp-runner-pin] 앵커가 {found}회 나온다. 1회여야 한다: {path}", file=sys.stderr)
        print(MISMATCH, file=sys.stderr)
        return 1
    path.write_text(source.replace(RELEASED, PATCHED))
    print(f"[acp-runner-pin] 적용: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(apply(Path(sys.argv[1])))
