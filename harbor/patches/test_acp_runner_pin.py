#!/usr/bin/env python3
"""Offline regression test for the patch pinning agent-client-protocol in the ACP runner venv.

SKIP (exit 0) only when importing harbor raises `ImportError` (not installed).

Run: python3 patches/test_acp_runner_pin.py
"""

import importlib.util
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

from agents import acp_runner_compat
from harbor.agents.installed import acp

from patches import acp_runner_pin as patch


def _check_applier(installed: Path, source: str, failures: list[str]) -> None:
    if patch.PATCHED in source:
        failures.append("설치된 harbor 가 이미 판을 고정한다. 패치를 지울 때다")
    found = source.count(patch.RELEASED)
    if found != 1:
        failures.append(f"앵커가 {found}회 나온다(1회여야 함): {installed}")
        return
    expected = source.replace(patch.RELEASED, patch.PATCHED)

    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / installed.name
        shutil.copyfile(installed, target)
        if patch.apply(target) != 0:
            failures.append("복사본에 적용이 실패했다")
        if target.read_text() != expected:
            failures.append("앵커 밖이 바뀌었거나 앵커가 교체 후 문장과 다르다")
        if patch.apply(target) != 0 or target.read_text() != expected:
            failures.append("두 번째 적용이 nonzero 를 냈거나 파일을 바꿨다")

        for label, text in {
            "앵커가 없는": source.replace(patch.RELEASED, ""),
            "앵커가 두 번 나오는": source + "\n" + patch.RELEASED,
        }.items():
            path = Path(tmp) / "broken.py"
            path.write_text(text)
            if patch.apply(path) == 0:
                failures.append(f"{label} 파일에 0 을 냈다")
            if path.read_text() != text:
                failures.append(f"{label} 파일을 바꿨다")


def _check_install_command(source: str, failures: list[str]) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as handle:
        handle.write(source.replace(patch.RELEASED, patch.PATCHED))
    spec = importlib.util.spec_from_file_location("acp_patched", handle.name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    os.unlink(handle.name)

    agent = object.__new__(module.AcpAgent)
    venv = module.AcpAgent._RUNNER_VENV_PATH
    requirement = patch.REQUIREMENT
    for kind in ("binary", "npx", "uvx"):
        command = agent._build_dependencies_command(kind)
        if f"pip install --python {venv}/bin/python {requirement}\n" not in command:
            failures.append(f"{kind} 준비 명령이 {requirement} 를 설치하지 않는다")


def _check_same_requirement(failures: list[str]) -> None:
    """The build patch and the adapter (`AcpRunnerCompat`) pin the same version."""
    if acp_runner_compat.ACP_REQUIREMENT != patch.REQUIREMENT:
        failures.append(
            f"두 경로의 판이 다르다: {acp_runner_compat.ACP_REQUIREMENT} != {patch.REQUIREMENT}"
        )


def _check_compat_pins_unpatched_source(failures: list[str]) -> None:
    """The adapter's setup command installs that version even on the upstream `AcpAgent`."""

    class _Pinned(acp_runner_compat.AcpRunnerCompat, acp.AcpAgent):
        pass

    agent = object.__new__(_Pinned)
    venv = acp.AcpAgent._RUNNER_VENV_PATH
    for kind in ("binary", "npx", "uvx"):
        command = agent._build_dependencies_command(kind)
        if f"pip install --python {venv}/bin/python {patch.REQUIREMENT}\n" not in command:
            failures.append(f"{kind}: 패치 없는 상류 위에서 어댑터가 판을 고정하지 않는다")


def main() -> int:
    failures: list[str] = []
    installed = Path(acp.__file__)
    source = installed.read_text()
    _check_same_requirement(failures)
    if patch.PATCHED not in source:
        _check_compat_pins_unpatched_source(failures)
    _check_applier(installed, source, failures)
    if not failures:
        _check_install_command(source, failures)
    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print("OK: 두 경로의 판 일치, 패치 없는 상류의 고정, 앵커 1회, 앵커 밖 불변, 멱등, 준비 명령")
    return 0


if __name__ == "__main__":
    sys.exit(main())
