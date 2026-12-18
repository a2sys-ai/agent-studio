#!/usr/bin/env python3
"""Build a runtime sample from the output of a real trial.

Samples live in `samples/<runtime>/` for `test_runtime_samples.py`, keeping only the files the
Run screen values are computed from (`result.json`, ATIF parts, mini-swe-agent's cost
trajectory, raw tool records). Long text, which holds instructions and model output, becomes its
length plus a short hash, so equal ids still pair up; strings of up to `MAX_TEXT` characters
(model names, ids, timestamps) are kept. In raw JSONL records, a long string holding a JSON object
or array is scrubbed inside instead, so exit codes the adapters read survive.

SDK span JSONL files, for runtimes whose SDK writes spans, are fetched separately from the trace
bucket (`AGENT_TRACE_URI`) and passed after the runtime.

Usage: python3 harbor/make_runtime_sample.py <trial directory> <runtime> [SDK span JSONL ...]
"""

import hashlib
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SAMPLES = HERE / "samples"
SDK_SPANS = "sdk-spans.jsonl"

# Decoded before scrubbing, so the tokens and cost in `attrs` survive.
ENCODED = ("input", "output", "error", "attrs")

# Longer strings are scrubbed. ISO 8601 timestamps (32 characters with microseconds and offset)
# and tool call ids are shorter.
MAX_TEXT = 40

# 64 bits: two of 5,000 strings collide with a chance of about 7e-13.
DIGEST = 16

RESULT = "result.json"
FILES = (RESULT, "agent/mini-swe-agent.trajectory.json")
TRAJECTORY_GLOB = "agent/trajectory*.json"

RAW_FILES = ("agent/openhands.trajectory.json",)
RAW_JSONL_GLOBS = (
    "agent/sessions/**/rollout-*.jsonl",
    "agent/hermes-session.jsonl",
    "agent/openclaw.session.jsonl",
)

# Short keys survive scrubbing (GitHub tokens are 40 characters), so a match deletes the sample.
SECRET = re.compile(
    r"sk-[A-Za-z0-9_-]{10}|gh[pousr]_[A-Za-z0-9]{10}|github_pat_|AIza[0-9A-Za-z_-]{10}"
    r"|(AKIA|ASIA)[0-9A-Z]{16}|Bearer [A-Za-z0-9._-]{10}|-----BEGIN [A-Z ]*PRIVATE KEY"
)


def scrubbed(value: Any, *, decode: bool = False) -> Any:
    """Replace long strings with a length-and-hash placeholder, keeping structure, numbers and
    short strings.

    With `decode`, long strings that decode to a JSON object or array are scrubbed inside and
    re-encoded.
    """
    if isinstance(value, str):
        if len(value) <= MAX_TEXT:
            return value
        try:
            decoded = json.loads(value) if decode else None
        except ValueError:
            decoded = None
        if isinstance(decoded, dict | list):
            return json.dumps(scrubbed(decoded, decode=True), ensure_ascii=False)
        digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:DIGEST]
        return f"<{len(value)}자 {digest}>"
    if isinstance(value, list):
        return [scrubbed(item, decode=decode) for item in value]
    if isinstance(value, dict):
        return {key: scrubbed(item, decode=decode) for key, item in value.items()}
    return value


def scrubbed_span(line: str) -> str:
    """Scrub one span line: decode the encoded fields, scrub them and re-encode.

    A field that is not JSON is scrubbed as plain text.
    """
    row = json.loads(line)
    for key in ENCODED:
        value = row.get(key)
        if not isinstance(value, str):
            continue
        try:
            row[key] = json.dumps(scrubbed(json.loads(value)), ensure_ascii=False)
        except ValueError:
            row[key] = scrubbed(value)
    return json.dumps(row, ensure_ascii=False)


def make(trial: Path, runtime: str, span_files: list[Path] | None = None) -> Path:
    """Recreate `samples/<runtime>/` from `trial`, deleting what was there.

    Refuses without `result.json`. A credential shape in the output deletes the sample and stops.
    """
    if not (trial / RESULT).is_file():
        raise SystemExit(f"{trial / RESULT} 이 없다. trial 디렉터리를 넘긴다")
    target = SAMPLES / runtime
    shutil.rmtree(target, ignore_errors=True)
    # Runtimes with SDK spans get no ATIF, since the plugin does not convert it.
    trajectories = [] if span_files else sorted(trial.glob(TRAJECTORY_GLOB))
    sources = [trial / name for name in FILES + RAW_FILES] + trajectories
    for source in sources:
        if not source.is_file():
            continue
        destination = target / source.relative_to(trial)
        destination.parent.mkdir(parents=True, exist_ok=True)
        payload = scrubbed(json.loads(source.read_text(encoding="utf-8")))
        destination.write_text(
            json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )
    for source in sorted(path for pattern in RAW_JSONL_GLOBS for path in trial.glob(pattern)):
        destination = target / source.relative_to(trial)
        destination.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            json.dumps(scrubbed(json.loads(line), decode=True), ensure_ascii=False)
            for line in source.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        destination.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if span_files:
        lines = [
            scrubbed_span(line)
            for path in span_files
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        (target / SDK_SPANS).write_text("\n".join(lines) + "\n", encoding="utf-8")
    leaked = [
        str(path.relative_to(target))
        for path in sorted(target.rglob("*"))
        if path.is_file() and SECRET.search(path.read_text(encoding="utf-8"))
    ]
    if leaked:
        shutil.rmtree(target)
        raise SystemExit(f"자격증명 모양의 글자가 남아 샘플을 지웠다: {', '.join(leaked)}")
    return target


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    print(make(Path(sys.argv[1]), sys.argv[2], [Path(p) for p in sys.argv[3:]]))
