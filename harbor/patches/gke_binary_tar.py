"""Download tars from harbor's GKE environment over a binary websocket and extract them as they
arrive. Runs once at build time.

## Why

harbor 0.25.0 reads `tar cf -` output in text mode, so undecodable bytes become U+FFFD and
`tarfile` silently drops later entries. It also holds the whole tar about three times in memory,
which can OOMKill the runner.

## What changes

The binary part matches upstream PR https://github.com/harbor-framework/harbor/pull/3161 (head
`1a0ffc7`): tar downloads open the stream with `binary=True`. The receiving part is ours:
`GKEEnvironment._receive_tar` extracts the stream as it arrives, following harbor's
`tar_transfer.extract_dir` and its error messages.

## When to remove

Once the installed harbor has PR 3161 and receives tars without collecting them, remove this
file, its `.txt` files and its `Dockerfile` call; with only PR 3161, keep the receiving part.

## Why all three regions must match

A missing anchor writes nothing and exits nonzero, so no image is partly patched.
"""

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent

# (before, after) per region name. "before" is the source of the installed harbor 0.25.0.
REGIONS = {
    name: (
        (_HERE / f"gke_{name}_released.txt").read_text(),
        (_HERE / f"gke_{name}_patched.txt").read_text(),
    )
    for name in ("download_file", "download_dir", "dind_download")
}

MISMATCH = (
    "[gke-binary] harbor 판이 바뀌었다. 상류가 #3161 같은 수정을 출시했으면 이 패치와 Dockerfile "
    "호출을 지우고, 아니면 구간을 새 판에 맞춘다."
)


def apply(path: Path) -> int:
    """Patch the three regions in `path`; does nothing if they are already patched."""
    source = path.read_text()
    if all(patched in source and released not in source for released, patched in REGIONS.values()):
        print(f"[gke-binary] 이미 적용됨: {path}")
        return 0
    for name, (released, _) in REGIONS.items():
        found = source.count(released)
        if found != 1:
            print(
                f"[gke-binary] {name} 앵커가 {found}회 나온다. 1회여야 한다: {path}",
                file=sys.stderr,
            )
            print(MISMATCH, file=sys.stderr)
            return 1
    for released, patched in REGIONS.values():
        source = source.replace(released, patched)
    path.write_text(source)
    print(f"[gke-binary] 적용: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(apply(Path(sys.argv[1])))
