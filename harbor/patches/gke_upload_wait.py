"""Make harbor's GKE tar uploads wait for extraction in the pod to finish. Runs once at build
time.

## Why

harbor 0.25.0 `environments/gke.py` closes the upload after at most one second without checking
tar's exit, so the next command can run before the files exist.

## What changes

`upload_file`, `upload_dir` and compose's `_tar_extract_to_pod` use three helpers:

- `_tar_extract_command`: `head -c <size> | tar xf -`, since busybox tar waits for stdin to close
  and closing only stdin depends on the cluster's channel protocol.
- `_write_tar_and_wait`: sends in chunks and reads the exit code in a worker thread; a failure
  raises `RuntimeError` for the caller's `@retry`.
- `_only_root_dir_metadata_failed`: GNU tar's exit 2 for only the target directory's metadata,
  as a non-root user, is a warning.

Folders stream through `GKEEnvironment._DirTar` instead of a whole tar in memory.

## When to remove

Once the installed harbor waits for tar and checks its exit code (upstream PR
https://github.com/harbor-framework/harbor/pull/3927), remove this file, its `.txt` files and its
`Dockerfile` call; keep `_DirTar` if folder tars are still held in memory.

## Why all four regions must match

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
    for name in ("upload_file", "upload_dir", "tar_extract_to_pod", "tar_upload_dir")
}

MISMATCH = (
    "[gke-upload-wait] harbor 판이 바뀌었다. 상류 업로드가 tar 종료를 기다리면 이 패치와 "
    "Dockerfile 호출을 지우고, 아니면 구간을 새 판에 맞춘다."
)


def apply(path: Path) -> int:
    """Patch the four regions in `path`; does nothing if they are already patched."""
    source = path.read_text()
    if all(patched in source and released not in source for released, patched in REGIONS.values()):
        print(f"[gke-upload-wait] 이미 적용됨: {path}")
        return 0
    for name, (released, _) in REGIONS.items():
        found = source.count(released)
        if found != 1:
            print(
                f"[gke-upload-wait] {name} 앵커가 {found}회 나온다. 1회여야 한다: {path}",
                file=sys.stderr,
            )
            print(MISMATCH, file=sys.stderr)
            return 1
    for released, patched in REGIONS.values():
        source = source.replace(released, patched)
    path.write_text(source)
    print(f"[gke-upload-wait] 적용: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(apply(Path(sys.argv[1])))
