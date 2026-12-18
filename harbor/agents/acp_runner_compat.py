"""Work around three places where the harbor 0.25.0 ACP runner stalls or dies.

For adapters that subclass harbor's `AcpAgent`, such as `PrimeAgent`: session model negotiation
(`run`), task text in runner arguments (`exec_as_agent`) and the unpinned agent-client-protocol
(`_build_dependencies_command`). This class must come before `AcpAgent` in the MRO.
"""

from __future__ import annotations

import os
import re
import shlex
import tempfile
from typing import Any

from harbor.environments.base import BaseEnvironment

# Must match `REQUIREMENT` in `harbor/patches/acp_runner_pin.py`; that patch's test checks it.
ACP_REQUIREMENT = "agent-client-protocol==0.12.1"

# Matches the unpinned agent-client-protocol install in the upstream setup command
# (`AcpAgent._build_dependencies_command`).
_UNPINNED_ACP = re.compile(r"(pip install --python \S+ )agent-client-protocol(?=\s|$)")

# Next to the runner so the same user that runs it can read it.
INSTRUCTION_PATH = "/installed-agent/acp-instruction.txt"

# Keeps the task text out of every `/proc/<pid>/cmdline`. Not `python -c`, which puts the task's
# working directory first on `sys.path`, where a `logging.py` could shadow the standard library.
#
# It also stamps every line of `acp-events.jsonl` with the time the runner received the event
# (`EVENT_TIME`, ISO 8601 UTC). harbor 0.25.0's runner writes only `event_type` and `payload`
# (`HarborAcpClient._record`), so nothing could tell when a step happened. The runner is loaded as
# a module rather than run as `__main__`, so its `_record` can be replaced before `main` starts.
EVENT_TIME = "timestamp"
RUNNER_LOADER_PATH = "/installed-agent/acp_runner_loader.py"
RUNNER_LOADER = (
    "import importlib.util,json,sys\n"
    "from datetime import datetime,timezone\n"
    "a=sys.argv[2:]\n"
    "for i,x in enumerate(a):\n"
    " if x.startswith('--instruction-file='):\n"
    "  a[i]='--instruction='+open(x.split('=',1)[1],encoding='utf-8',newline='').read()\n"
    "sys.argv=[sys.argv[1],*a]\n"
    "s=importlib.util.spec_from_file_location('acp_runner',sys.argv[0])\n"
    "m=importlib.util.module_from_spec(s)\n"
    "sys.modules[s.name]=m\n"
    "s.loader.exec_module(m)\n"
    "def record(self,event_type,payload):\n"
    " e={'event_type':event_type,'payload':m._jsonable(payload),\n"
    f"  '{EVENT_TIME}':datetime.now(timezone.utc).isoformat()}}\n"
    " with self._events_path.open('a',encoding='utf-8') as f:\n"
    "  f.write(json.dumps(e,ensure_ascii=False)+'\\n')\n"
    "m.HarborAcpClient._record=record\n"
    "raise SystemExit(m.main())\n"
)

# harbor 0.25.0's GKE `upload_file` does not wait for the tar extraction to finish.
_UPLOAD_WAIT_SEC = 60


async def _upload_bytes(environment: BaseEnvironment, data: bytes, target: str) -> None:
    """`upload_file` sends the content over exec's stdin, keeping it out of process arguments.
    Uploaded as 0644 because the agent may not run as root.
    """
    fd, path = tempfile.mkstemp(prefix="acp-upload-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(path, 0o644)
        await environment.upload_file(path, target)
    finally:
        os.unlink(path)


def _wait_for_uploads(sizes: dict[str, int]) -> str:
    """A bash command that waits until every file in `sizes` reaches its byte count.

    Exits 1 after `_UPLOAD_WAIT_SEC`. Sizes keep the task text out of the command.
    """
    ready = " && ".join(f'[ "$(wc -c < {path})" -eq {size} ]' for path, size in sizes.items())
    return (
        f"until {{ {ready}; }} 2>/dev/null; do"
        f" [ $SECONDS -ge {_UPLOAD_WAIT_SEC} ] && exit 1; sleep 0.5; done"
    )


class AcpRunnerCompat:
    def _build_dependencies_command(self, kind: Any) -> str:
        """Pin the agent-client-protocol install in the upstream setup command to `ACP_REQUIREMENT`.

        Release 1.0.0 lacks the `text_block` the runner imports. Covers runs without the image
        patch, such as a local `harbor run`. Raises if neither the line nor the pin is found.
        """
        command = super()._build_dependencies_command(kind)  # type: ignore[misc]
        pinned, found = _UNPINNED_ACP.subn(rf"\g<1>{ACP_REQUIREMENT}", command)
        if found == 1 or (found == 0 and ACP_REQUIREMENT in command):
            return pinned
        raise RuntimeError(
            f"ACP 준비 명령에서 agent-client-protocol 설치 줄을 {found}개 찾았다. "
            f"{ACP_REQUIREMENT} 로 고정할 수 없다"
        )

    async def exec_as_agent(
        self,
        environment: BaseEnvironment,
        command: str,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        timeout_sec: int | None = None,
    ) -> Any:
        """Take the task text out of the runner command and upload it as a file for the loader.

        A model killing processes by a name from the task would otherwise kill the runner too.
        Commands without both parts are sent unchanged.
        """
        instruction = getattr(self, "_last_instruction", None)
        venv_python = f"{self._RUNNER_VENV_PATH}/bin/python"  # type: ignore[attr-defined]
        runner = self._RUNNER_REMOTE_PATH  # type: ignore[attr-defined]
        launch = f"{venv_python} {runner}"
        argument = f"--instruction={shlex.quote(instruction)}" if instruction else None
        if argument and launch in command and argument in command:
            files = {
                RUNNER_LOADER_PATH: RUNNER_LOADER.encode("utf-8"),
                INSTRUCTION_PATH: instruction.encode("utf-8"),
            }
            for target, data in files.items():
                await _upload_bytes(environment, data, target)
            sizes = {target: len(data) for target, data in files.items()}
            result = await environment.exec(_wait_for_uploads(sizes))
            if result.return_code != 0:
                raise RuntimeError(
                    f"로더나 과제 문장 파일이 {_UPLOAD_WAIT_SEC}초 안에 다 쓰이지 않았다: {sizes}"
                )
            command = command.replace(
                launch, f"{venv_python} {RUNNER_LOADER_PATH} {runner}", 1
            ).replace(argument, f"--instruction-file={INSTRUCTION_PATH}", 1)
        return await super().exec_as_agent(  # type: ignore[misc]
            environment, command=command, env=env, cwd=cwd, timeout_sec=timeout_sec
        )

    async def run(self, instruction: str, environment: BaseEnvironment, context: Any) -> None:
        """Skip harbor's session model negotiation.

        With agent-client-protocol 0.12.1 the runner fails the trial when it cannot switch the
        model, so `model_name` is cleared for this call; adapters pass the model themselves.
        """
        requested, self.model_name = self.model_name, None
        try:
            await super().run(instruction, environment, context)  # type: ignore[misc]
        finally:
            self.model_name = requested
