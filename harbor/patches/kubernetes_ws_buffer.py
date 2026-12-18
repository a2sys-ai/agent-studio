"""Make the kubernetes `WSClient` accumulate binary channel buffers in a bytearray. Runs once at
build time.

## Why

In kubernetes 37.0.1 `stream/ws_client.py`, `WSClient.update` reads every frame that has
already arrived (`_frames_immediately_available`) and appends each one with
`self._channels[channel] += data`. On a binary channel that buffer is bytes, so every append
copies the whole buffer and the copying grows with the square of the size. While harbor's GKE
environment downloads tens of MB of `/logs/agent` as a tar at the end of a trial
(`download_dir`), the runner pod exceeds its memory limit and is OOMKilled.

A bytearray appends in place, so copying grows linearly. The readers (`peek_channel`,
`read_channel`, `readline_channel`) convert to bytes on the way out, so callers get the same
type. Text channels stay str.

## When to remove

Remove this file, the four `ws_client_*.txt` files next to it and its call in `Dockerfile` once
the installed kubernetes `update` appends binary data without copying the whole buffer.
Upgrading kubernetes removes the anchors, so the build and the test next to this file fail
first.

## Why both regions must match

Patching only the append side would hand callers a bytearray instead of bytes; patching only
the read side would not reduce memory. If any anchor is missing, nothing is written and the
script exits nonzero.
"""

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent

# (before, after) per region name. "before" is the source of the installed kubernetes 37.0.1.
REGIONS = {
    name: (
        (_HERE / f"ws_client_{name}_released.txt").read_text(),
        (_HERE / f"ws_client_{name}_patched.txt").read_text(),
    )
    for name in ("read", "append")
}

MISMATCH = (
    "[ws-buffer] kubernetes 판이 바뀌었다. 상류 update 가 binary 채널을 복사 없이 붙이면 이 패치와 "
    "Dockerfile 호출을 지우고, 아니면 구간을 새 판에 맞춘다."
)


def apply(path: Path) -> int:
    source = path.read_text()
    if all(patched in source and released not in source for released, patched in REGIONS.values()):
        print(f"[ws-buffer] 이미 적용됨: {path}")
        return 0
    for name, (released, _) in REGIONS.items():
        found = source.count(released)
        if found != 1:
            print(
                f"[ws-buffer] {name} 앵커가 {found}회 나온다. 1회여야 한다: {path}",
                file=sys.stderr,
            )
            print(MISMATCH, file=sys.stderr)
            return 1
    for released, patched in REGIONS.values():
        source = source.replace(released, patched)
    path.write_text(source)
    print(f"[ws-buffer] 적용: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(apply(Path(sys.argv[1])))
