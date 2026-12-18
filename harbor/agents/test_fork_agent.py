#!/usr/bin/env python3
"""Offline regression tests for ForkAgent's stage wiring.

Runs the fork agent on a fake environment in the order a harbor trial calls it (`setup`, `run`),
from the terminus-2 fixed sample (`backend/tests/unit/fork/fixtures`) with a fake model.

SKIP (exit 0) when harbor is not installed.
Run: python3 agents/test_fork_agent.py
"""

import asyncio
import copy
import json
import sys
import tempfile
import types
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend" / "src"))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

from harbor.agents.terminus_2 import Terminus2, tmux_session
from harbor.environments.base import ExecResult
from harbor.llms.base import BaseLLM, LLMResponse
from harbor.models.agent.context import AgentContext

from agents.fork_agent import (
    FORK_RECORD,
    ORIGINAL_FILES,
    ForkAgent,
    ForkFailed,
    UnforkableRun,
    fetch_original,
    original_rollout,
    with_model_kwargs,
)
from agents.fork_environment import ForkEnvironment
from agents.halt import PID_PATH
from agents.static_tools import STATIC_TOOLS_DIR, TASK_BIN_DIR
from studio.fork import AgentRef, ForkPoint, ForkSpec, Overrides
from studio.fork.environment import Halt, HaltError
from studio.fork.harnesses import AgentSetup

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "backend" / "tests" / "unit" / "fork" / "fixtures" / "terminus-2-failure.json"
POINT = 5
DONE = json.dumps({"analysis": "", "plan": "", "commands": [], "task_complete": True})


class _FakeLLM(BaseLLM):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[list[dict[str, Any]]] = []

    async def call(self, prompt: str, message_history: list | None = None, **kwargs):
        self.calls.append(
            [*copy.deepcopy(message_history or []), {"role": "user", "content": prompt}]
        )
        return LLMResponse(content=DONE)

    def get_model_context_limit(self) -> int:
        return 1_000_000

    def get_model_output_limit(self) -> int | None:
        return None


class _NoWait:
    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio, name)

    async def sleep(self, seconds: float) -> None:
        pass


class _StubEnv:
    """harbor environment mimicking tmux commands and file operations; sent keys fill the screen."""

    default_user = None

    def __init__(self) -> None:
        self.screen: list[str] = []
        self.files: dict[str, bytes] = {}
        self.broken = False

    async def exec(self, command, cwd=None, env=None, timeout_sec=None, user=None) -> ExecResult:
        if self.broken:
            raise ConnectionError("pod 이 사라졌다")
        if "send-keys" in command:
            self.screen.append(command)
        if "capture-pane" in command:
            return ExecResult(stdout="\n".join(self.screen), stderr="", return_code=0)
        return ExecResult(stdout="", stderr="", return_code=0)

    async def is_file(self, path: str, user=None) -> bool:
        return path in self.files

    async def upload_file(self, source_path, target_path: str) -> None:
        self.files[str(target_path)] = Path(source_path).read_bytes()

    async def download_file(self, source_path: str, target_path) -> None:
        Path(target_path).write_bytes(self.files[source_path])


def _original(root: Path) -> Path:
    """Writes the fixed sample shaped as an original trial directory, restoring the erased agent
    block."""
    original = root / "original"
    (original / "agent").mkdir(parents=True)
    trajectory = json.loads(FIXTURE.read_text())[0]
    trajectory["agent"] = {
        "name": "terminus-2",
        "version": "2.0.0",
        "model_name": "recorded/model",
        "extra": {"parser": "json"},
    }
    (original / "agent" / "trajectory.json").write_text(json.dumps(trajectory))
    # A trial launched by import path instead of harness name, as Studio adapters do.
    agent = {
        "import_path": "agents.some_adapter:SomeAgent",
        "model_name": "recorded/model",
        "kwargs": {"tmux_pane_width": 200},
    }
    (original / "config.json").write_text(json.dumps({"agent": agent}))
    (original / "agent" / "session.json").write_text("{}")
    (original / "result.json").write_text(json.dumps({"agent_result": {"metadata": {}}}))
    record = {"agent": {"kind": "runner_image", "ref": "harbor-runner:abc", "reason": None}}
    (original / "start-environment.json").write_text(json.dumps(record))
    return original


def _agent(
    root: Path,
    overrides: Overrides | None = None,
    point: int = POINT,
    model_kwargs: dict[str, Any] | None = None,
) -> ForkAgent:
    spec = ForkSpec(
        forked_from=ForkPoint(rollout_id="rollout-1", part=0, step_id=point),
        overrides=overrides or Overrides(),
    )
    logs = root / "trial" / "agent"
    logs.mkdir(parents=True)
    return ForkAgent(
        logs_dir=logs,
        model_name="recorded/model",
        fork_spec=spec.to_dict(),
        original=str(_original(root)),
        model_kwargs=json.dumps(model_kwargs) if model_kwargs is not None else None,
    )


def _record(agent: ForkAgent) -> dict[str, Any]:
    return json.loads((agent.logs_dir.parent / FORK_RECORD).read_text())


def _check_fork_runs_through(root: Path) -> list[str]:
    out: list[str] = []
    llm = _FakeLLM()
    Terminus2._init_llm = lambda self, **kwargs: llm  # type: ignore[method-assign]
    agent = _agent(root)
    env = _StubEnv()
    context = AgentContext()
    asyncio.run(agent.setup(env))  # type: ignore[arg-type]
    asyncio.run(agent.run("과제 지시문", env, context))  # type: ignore[arg-type]

    record = _record(agent)
    if record.get("error") is not None or record["replay"]["status"] != "unchecked":
        out.append(f"replay 가 끝까지 가지 않았다: {record}")
    if record["forked_from"]["step_id"] != POINT:
        out.append(f"fork 기록에 지점이 없다: {record['forked_from']}")
    sent = [line for line in env.screen if "send-keys" in line]
    if record["replay"]["replayed_calls"] == 0 or len(sent) < record["replay"]["replayed_calls"]:
        out.append(f"기록된 키 입력이 environment 로 가지 않았다: {len(sent)}건")
    written = json.loads((agent.logs_dir / "trajectory.json").read_text())["steps"]
    if [step.get("is_copied_context") for step in written[:POINT]] != [True] * POINT:
        out.append("지점까지의 스텝이 복사로 표시되지 않았다")
    if len(written) <= POINT or not llm.calls:
        out.append("하네스가 지점 뒤로 이어 가지 않았다")
    if context.n_input_tokens is None:
        out.append("이어 간 기록의 토큰 합계가 context 에 옮겨지지 않았다")
    # The sample has no raw conversation, so it is rebuilt from ATIF; the record says so and why.
    if record.get("conversation") != {
        "source": "rebuilt",
        "reason": "원래 trial 이 대화 원문을 남기지 않았다",
    }:
        out.append(f"대화를 어떻게 되살렸는지 남지 않았다: {record.get('conversation')}")
    # Without a start environment record the version is unknown; the original's is not copied.
    if (record.get("harness") or {}).get("ref") is not None:
        out.append(f"모르는 러너 이미지 판을 원래 판으로 적었다: {record.get('harness')}")
    return out


def _check_the_runner_that_ran_is_the_harness_ref(root: Path) -> list[str]:
    """A harness versioned by runner image records the runner that ran this trial as its version."""
    Terminus2._init_llm = lambda self, **kwargs: _FakeLLM()  # type: ignore[method-assign]
    agent = _agent(root)
    own = {"agent": {"kind": "runner_image", "ref": "harbor-runner:def", "reason": None}}
    (agent.logs_dir.parent / "start-environment.json").write_text(json.dumps(own))
    asyncio.run(agent.setup(_StubEnv()))  # type: ignore[arg-type]
    asyncio.run(agent.run("과제 지시문", _StubEnv(), AgentContext()))  # type: ignore[arg-type]

    ref = _record(agent)["harness"]["ref"]
    if ref != {"kind": "runner_image", "ref": "harbor-runner:def"}:
        return [f"실제 러너를 판으로 적지 않았다: {ref}"]
    return []


def _check_a_cancelled_resume_keeps_the_conversation(root: Path) -> list[str]:
    """When a timeout cuts off the harness, fork.json still says how the conversation was built."""

    class _HangingLLM(_FakeLLM):
        async def call(self, prompt: str, message_history: list | None = None, **kwargs):
            await asyncio.Event().wait()

    Terminus2._init_llm = lambda self, **kwargs: _HangingLLM()  # type: ignore[method-assign]
    agent = _agent(root)

    async def run_and_cancel() -> None:
        await agent.setup(_StubEnv())  # type: ignore[arg-type]
        task = asyncio.create_task(agent.run("과제 지시문", _StubEnv(), AgentContext()))  # type: ignore[arg-type]
        for _ in range(200):
            await asyncio.sleep(0)
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    asyncio.run(run_and_cancel())
    conversation = _record(agent).get("conversation")
    if (conversation or {}).get("source") != "rebuilt":
        return [f"끊긴 하네스의 대화 복원 방식이 남지 않았다: {conversation}"]
    return []


def _check_original_rollout(root: Path) -> list[str]:
    original = original_rollout(_original(root))
    out: list[str] = []
    if (original.agent.name, original.agent.version) != ("terminus-2", "2.0.0"):
        out.append(f"하네스 이름과 판을 ATIF 에서 읽지 않았다: {original.agent}")
    if original.agent.ref != AgentRef("runner_image", "harbor-runner:abc"):
        out.append(f"하네스를 받은 판을 시작 환경 기록에서 읽지 않았다: {original.agent.ref}")
    if original.agent.model != "recorded/model" or original.agent.kwargs != {
        "tmux_pane_width": 200
    }:
        out.append(f"모델과 하네스 인자를 config.json 에서 읽지 않았다: {original.agent}")
    if original.metadata != {} or not (original.files / "session.json").is_file():
        out.append(
            f"metadata 나 하네스 원본 파일 자리가 어긋난다: {original.metadata}, {original.files}"
        )
    if len(original.trajectory) != 1:
        out.append(f"ATIF 조각 수가 어긋난다: {len(original.trajectory)}")
    return out


def _stored_original(root: Path) -> Path:
    """The original trial as the runner leaves it in the results directory, with its grading."""
    original = _original(root)
    (original / "agent" / "session.json").unlink()
    (original / "agent" / "trajectory.cont-1.json").write_text(
        (original / "agent" / "trajectory.json").read_text()
    )
    (original / "verifier").mkdir()
    (original / "verifier" / "reward.txt").write_text("1.0")
    return original


def _files(directory: Path) -> dict[str, bytes]:
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


class _FakeBlob:
    def __init__(self, name: str, content: bytes) -> None:
        self.name, self._content = name, content

    def download_to_filename(self, filename: Path) -> None:
        Path(filename).write_bytes(self._content)


class _FakeStorageClient:
    """`google.cloud.storage.Client` holding one bucket's objects."""

    objects: dict[str, bytes] = {}

    def list_blobs(self, bucket: str, prefix: str) -> list[_FakeBlob]:
        return [
            _FakeBlob(name, content)
            for name, content in self.objects.items()
            if name.startswith(prefix)
        ]


@contextmanager
def _fake_gcs(objects: dict[str, bytes]):
    """Stand in for `google.cloud.storage`, which the harbor test environment does not install."""
    storage = types.ModuleType("google.cloud.storage")
    storage.Client = _FakeStorageClient  # type: ignore[attr-defined]
    _FakeStorageClient.objects = objects
    saved = {name: sys.modules.get(name) for name in ("google.cloud", "google.cloud.storage")}
    cloud = saved["google.cloud"] or types.ModuleType("google.cloud")
    had_storage = hasattr(cloud, "storage")
    previous = getattr(cloud, "storage", None)
    cloud.storage = storage  # type: ignore[attr-defined]
    sys.modules["google.cloud"], sys.modules["google.cloud.storage"] = cloud, storage
    try:
        yield
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
        if had_storage:
            cloud.storage = previous  # type: ignore[attr-defined]
        else:
            del cloud.storage  # type: ignore[attr-defined]


def _check_a_local_original_is_fetched_like_one_on_gcs(root: Path) -> list[str]:
    original = _stored_original(root)
    before = _files(original)
    wanted = {name: content for name, content in before.items() if ORIGINAL_FILES.fullmatch(name)}
    into = root / "into"
    into.mkdir()
    out: list[str] = []

    fetched = fetch_original(f"file://{original}/", into)

    if fetched != into:
        out.append(f"file:// fetch did not return into: {fetched}")
    got = _files(into)
    if sorted(got) != sorted(wanted):
        out.append(f"file:// fetch got {sorted(got)}, the original matches {sorted(wanted)}")
    if got != wanted:
        out.append("file:// fetch changed the content of a file")
    if "verifier/reward.txt" in got:
        out.append("file:// fetch took the original's grading (verifier/reward.txt)")
    try:
        agent = original_rollout(into).agent
    except FileNotFoundError as exc:
        out.append(f"the fetched trial cannot be read as a rollout: {exc}")
    else:
        if (agent.name, agent.model) != ("terminus-2", "recorded/model"):
            out.append(f"the fetched trial does not read as the original harness: {agent}")
    if _files(original) != before:
        out.append("file:// fetch changed the original trial directory")

    prefix = "runs/run-1/jobs/run-1/trial/"
    objects = {f"{prefix}{name}": content for name, content in before.items()}
    objects["runs/run-1/jobs/run-1/trial-2/result.json"] = b"{}"
    from_gcs = root / "from-gcs"
    from_gcs.mkdir()
    with _fake_gcs(objects):
        fetched = fetch_original(f"gs://bucket/{prefix}", from_gcs)
    if fetched != from_gcs or sorted(_files(from_gcs)) != sorted(got):
        out.append(f"gs:// fetch got {sorted(_files(from_gcs))}, file:// got {sorted(got)}")
    return out


def _check_a_relative_file_uri_is_refused(root: Path) -> list[str]:
    try:
        fetch_original("file://relative/trial", root)
    except ValueError:
        return []
    return ["fetch_original accepted file://relative/trial"]


def _check_a_plain_path_is_used_in_place(root: Path) -> list[str]:
    original = _stored_original(root)
    into = root / "into"
    into.mkdir()
    fetched = fetch_original(str(original), into)
    out = [] if fetched == original else [f"a plain path came back as {fetched}"]
    if any(into.iterdir()):
        out.append("a plain path was copied into into")
    return out


class _StubAdapter:
    """Mimics a normal run's adapter, keeping its construction arguments and install session id."""

    HARNESS_COMMAND = "/installed-agent/acp-launch.sh"
    made: list[dict[str, Any]] = []

    def __init__(self, logs_dir: Path, model_name: str | None = None, **kwargs: Any) -> None:
        self.logs_dir, self.model_name, self.kwargs = logs_dir, model_name, kwargs
        self.session_id: str | None = None

    async def install(self, environment: Any) -> None:
        _StubAdapter.made.append(
            {"model": self.model_name, "kwargs": self.kwargs, "session_id": self.session_id}
        )


class _BaseInstalledModule:
    """Mimics a harness module that leaves install to the run base, keeping the command it gets."""

    installed_by_base = True
    received: list[Any] = []

    def __init__(self, original: Any, logs_dir: Path) -> None:
        self.conversation = None

    def check(self, plan: Any, target: Any) -> None:
        pass

    async def install(self, environment: Any, target: Any, *, installed: Any = None) -> None:
        _BaseInstalledModule.received.append(installed)


def _check_a_base_installed_harness_is_installed_by_its_adapter(root: Path) -> list[str]:
    """A harness that leaves install to the run base is installed by the original run's adapter,
    and the command goes to the module.

    The session id must be this trial's so the harness's run record is found in its Trace.
    """
    from agents import fork_agent

    out: list[str] = []
    agent = _agent(root, Overrides(model="fork/model"))
    config = root / "original" / "config.json"
    data = json.loads(config.read_text())
    data["agent"]["import_path"] = "agents.test_fork_agent:_StubAdapter"
    config.write_text(json.dumps(data))
    agent.session_id = "fix-git__fork__agent"
    original = fork_agent.module_class
    fork_agent.module_class = lambda name: _BaseInstalledModule  # type: ignore[assignment]
    try:
        asyncio.run(agent.setup(_StubEnv()))  # type: ignore[arg-type]
    finally:
        fork_agent.module_class = original  # type: ignore[assignment]

    import importlib

    made = importlib.import_module("agents.test_fork_agent")._StubAdapter.made
    if made != [
        {
            "model": "fork/model",
            "kwargs": {"tmux_pane_width": 200},
            "session_id": "fix-git__fork__agent",
        }
    ]:
        out.append(
            f"원래 어댑터를 fork 의 모델, 원래 인자, 이 trial 의 세션으로 설치하지 않았다: {made}"
        )
    received = _BaseInstalledModule.received
    if [getattr(r, "command", None) for r in received] != ["/installed-agent/acp-launch.sh"]:
        out.append(f"설치한 어댑터의 명령이 모듈에 넘어가지 않았다: {received}")
    return out


def _check_fork_of_a_fork(root: Path) -> list[str]:
    Terminus2._init_llm = lambda self, **kwargs: _FakeLLM()  # type: ignore[method-assign]
    first = _agent(root)
    context = AgentContext()
    asyncio.run(first.setup(_StubEnv()))  # type: ignore[arg-type]
    asyncio.run(first.run("과제 지시문", _StubEnv(), context))  # type: ignore[arg-type]
    # harbor's two files at trial end; the config is the fork agent's.
    trial = first.logs_dir.parent
    agent = {"import_path": "agents.fork_agent:ForkAgent", "model_name": "recorded/model"}
    (trial / "config.json").write_text(json.dumps({"agent": agent}))
    # As the progress plugin moves it.
    metadata = dict(context.metadata or {})
    messages = metadata.pop("all_messages", None)
    (first.logs_dir / "messages.json").write_text(json.dumps(messages, ensure_ascii=False))
    result = {"agent_result": {"metadata": metadata}}
    (trial / "result.json").write_text(json.dumps(result, ensure_ascii=False))

    out: list[str] = []
    original = original_rollout(trial)
    if original.agent.kwargs != {"tmux_pane_width": 200} or original.agent.name != "terminus-2":
        out.append(f"다시 fork 할 때 fork.json 의 하네스 설정을 읽지 않았다: {original.agent}")
    if not messages or original.metadata.get("all_messages") != messages:
        out.append("이어 간 대화 원문을 agent/messages.json 에서 읽지 않았다")
    steps = json.loads((first.logs_dir / "trajectory.json").read_text())["steps"]
    spec = ForkSpec(forked_from=ForkPoint("rollout-2", 0, steps[-1]["step_id"]))
    second_logs = root / "second" / "agent"
    second_logs.mkdir(parents=True)
    second = ForkAgent(
        logs_dir=second_logs,
        model_name="recorded/model",
        fork_spec=spec.to_dict(),
        original=str(trial),
    )
    env = _StubEnv()
    asyncio.run(second.setup(env))  # type: ignore[arg-type]
    asyncio.run(second.run("과제 지시문", env, AgentContext()))  # type: ignore[arg-type]
    record = _record(second)
    keystrokes = sum(
        1 for s in steps for c in s.get("tool_calls") or [] if c["function_name"] == "bash_command"
    )
    if record.get("error") is not None or record["replay"]["replayed_calls"] != keystrokes:
        out.append(
            f"원래 지점까지의 호출을 다시 replay 하지 않았다: {record['replay']}, {keystrokes}건"
        )
    return out


def _check_model_kwargs_follow_the_overridden_model(root: Path) -> list[str]:
    """A fork with a changed model starts the harness with the new model's limits; unknown fields
    drop the original values. `fork.json` keeps them for forking again."""
    out: list[str] = []
    old = AgentSetup("terminus-2", "2.0.0", None, "old/model", {"model_info": {"x": 1}, "keep": 1})
    if with_model_kwargs(old, {"model_info": None}).kwargs != {"keep": 1}:
        out.append("새 모델이 모르는 칸에서 원래 모델의 값을 지우지 않았다")

    new_limits = {"model_info": {"max_input_tokens": 58112}}
    agent = _agent(root / "override", Overrides(model="new/model"), model_kwargs=new_limits)
    asyncio.run(agent.setup(_StubEnv()))  # type: ignore[arg-type]
    harness = agent._harness  # noqa: SLF001
    if harness is None or harness.kwargs != {"tmux_pane_width": 200, **new_limits}:
        out.append(f"모델을 바꾼 fork 의 하네스 설정에 새 한도가 없다: {harness}")
    module_kwargs = getattr(agent._module, "_kwargs", None)  # noqa: SLF001
    if module_kwargs != {"tmux_pane_width": 200, **new_limits}:
        out.append(f"하네스 모듈이 새 한도로 띄우지 않는다: {module_kwargs}")

    same = _agent(root / "same", model_kwargs=new_limits)
    asyncio.run(same.setup(_StubEnv()))  # type: ignore[arg-type]
    if same._harness is None or same._harness.kwargs != {"tmux_pane_width": 200}:  # noqa: SLF001
        out.append(f"모델을 바꾸지 않은 fork 가 원래 설정을 바꿨다: {same._harness}")  # noqa: SLF001
    return out


def _check_summarized_fork_is_unforkable(root: Path) -> list[str]:
    """A fork split from a point after summarization lacks the earlier part's calls in its ATIF."""
    trial = _original(root)
    harness = {"name": "terminus-2", "version": "2.0.0", "model": "recorded/model", "kwargs": {}}
    record = {
        "forked_from": {"rollout_id": "r", "part": 1, "step_id": 3},
        "harness": harness,
    }
    (trial / FORK_RECORD).write_text(json.dumps(record))
    try:
        original_rollout(trial)
    except UnforkableRun:
        return []
    return ["요약 뒤 지점에서 갈라 온 fork 를 다시 fork 하려는데 막지 않았다"]


def _check_missing_original_is_infra(root: Path) -> list[str]:
    """When the original trial cannot be fetched (empty directory), the reason is infra."""
    empty = root / "empty"
    empty.mkdir()
    spec = ForkSpec(forked_from=ForkPoint("rollout-1", 0, POINT))
    logs = root / "trial" / "agent"
    logs.mkdir(parents=True)
    agent = ForkAgent(
        logs_dir=logs, model_name="recorded/model", fork_spec=spec.to_dict(), original=str(empty)
    )
    try:
        asyncio.run(agent.setup(_StubEnv()))  # type: ignore[arg-type]
    except ForkFailed:
        pass
    else:
        return ["원래 rollout 이 없는데 setup 을 통과했다"]
    error = _record(agent).get("error") or {}
    if error.get("kind") != "infra":
        return [f"원래 trial 을 받지 못한 것이 infra 로 남지 않았다: {error}"]
    return []


class _TimeoutEnv(_StubEnv):
    """Mimics the three ways a harbor environment reports a timeout."""

    def __init__(self, shape: str) -> None:
        super().__init__()
        self.shape = shape

    async def exec(self, command, cwd=None, env=None, timeout_sec=None, user=None) -> ExecResult:
        if self.shape == "docker":
            raise RuntimeError(f"Command timed out after {timeout_sec} seconds")
        if self.shape == "gke":
            message = f"Command timed out after {timeout_sec} seconds"
            return ExecResult(stdout=None, stderr=message, return_code=124)
        return ExecResult(stdout="", stderr="", return_code=124)


def _check_timeouts_become_timeout_error(root: Path) -> list[str]:
    """Docker's exception and GKE's 124 become the `TimeoutError` of the `Environment` contract.

    A command that exits with 124 on its own is left as is.
    """
    out: list[str] = []
    for shape in ("docker", "gke"):
        try:
            asyncio.run(ForkEnvironment(_TimeoutEnv(shape)).exec("sleep 9", timeout=1))  # type: ignore[arg-type]
        except TimeoutError:
            continue
        out.append(f"{shape} environment 의 시한 초과가 TimeoutError 가 아니다")
    result = asyncio.run(ForkEnvironment(_TimeoutEnv("exit")).exec("exit 124", timeout=1))  # type: ignore[arg-type]
    if result.exit_code != 124:
        out.append(f"명령이 스스로 낸 종료 코드 124 를 바꿨다: {result}")
    return out


def _check_spec_mismatch_is_recorded(root: Path) -> list[str]:
    agent = _agent(root, point=99)
    try:
        asyncio.run(agent.setup(_StubEnv()))  # type: ignore[arg-type]
    except ForkFailed:
        pass
    else:
        return ["없는 지점을 가리킨 fork 가 setup 을 통과했다"]
    error = _record(agent).get("error") or {}
    if error.get("kind") != "spec":
        return [f"명세와 기록이 맞지 않는 것이 spec 실패로 남지 않았다: {error}"]
    return []


def _check_rejection_is_recorded(root: Path) -> list[str]:
    agent = _agent(root, Overrides(agent=AgentRef("package", "9.9.9")))
    try:
        asyncio.run(agent.setup(_StubEnv()))  # type: ignore[arg-type]
    except ForkFailed:
        pass
    else:
        return ["다른 판으로 이어 가는 fork 가 setup 을 통과했다"]
    error = _record(agent).get("error") or {}
    if error.get("kind") != "harness":
        return [f"거절이 harness 실패로 남지 않았다: {error}"]
    return []


def _check_dead_environment_is_infra(root: Path) -> list[str]:
    Terminus2._init_llm = lambda self, **kwargs: _FakeLLM()  # type: ignore[method-assign]
    agent = _agent(root)
    env = _StubEnv()
    asyncio.run(agent.setup(env))  # type: ignore[arg-type]
    env.broken = True
    try:
        asyncio.run(agent.run("과제 지시문", env, AgentContext()))  # type: ignore[arg-type]
    except ForkFailed:
        pass
    else:
        return ["environment 가 죽었는데 run 이 끝까지 갔다"]
    record = _record(agent)
    if (record.get("error") or {}).get("kind") != "infra":
        return [f"environment 실패가 infra 로 남지 않았다: {record.get('error')}"]
    return []


class _NoTmuxEnv(_StubEnv):
    """A task container without tmux or package repository access; only the uploaded tmux runs."""

    def __init__(self) -> None:
        super().__init__()
        self.uploads: list[tuple[str, str]] = []

    async def exec(self, command, cwd=None, env=None, timeout_sec=None, user=None) -> ExecResult:
        installing = any(word in command for word in ("apt-get", "yum", "dnf", "apk", "curl"))
        if (
            installing
            or command.startswith("which ")
            or (
                "tmux" in command
                and not any(target.endswith("/tmux") for _, target in self.uploads)
            )
        ):
            return ExecResult(stdout="", stderr="not found", return_code=127)
        return await super().exec(command, cwd=cwd, env=env, timeout_sec=timeout_sec, user=user)

    async def upload_file(self, source_path, target_path: str) -> None:
        self.uploads.append((str(source_path), str(target_path)))
        if not str(source_path).startswith(STATIC_TOOLS_DIR):
            await super().upload_file(source_path, target_path)


def _check_a_task_without_tmux_gets_the_static_tmux(root: Path) -> list[str]:
    """A fork continuing terminus-2 uploads the runner image's static tmux when the task container
    lacks tmux, as `Terminus2Agent.setup` does, since upstream's apt install would fail."""
    Terminus2._init_llm = lambda self, **kwargs: _FakeLLM()  # type: ignore[method-assign]
    agent = _agent(root)
    env = _NoTmuxEnv()
    try:
        asyncio.run(agent.setup(env))  # type: ignore[arg-type]
    except ForkFailed as exc:
        return [f"tmux 없는 과제에서 fork 가 시작하지 못했다: {exc}"]
    if (f"{STATIC_TOOLS_DIR}/tmux", f"{TASK_BIN_DIR}/tmux") not in env.uploads:
        return [f"정적 tmux 를 과제 컨테이너에 올리지 않았다: {env.uploads}"]
    return []


class _HangingEnv:
    """An environment whose commands never finish; halt commands get the configured exit code."""

    def __init__(self, halt_exit: int) -> None:
        self.calls: list[tuple[str, str | None]] = []
        self.halt_exit = halt_exit

    async def exec(self, command, cwd=None, env=None, timeout_sec=None, user=None) -> ExecResult:
        self.calls.append((command, user))
        if "halt:" in command:
            return ExecResult(stdout="halt: stopped", stderr="", return_code=self.halt_exit)
        await asyncio.Event().wait()
        raise AssertionError("끝나지 않는 명령이 끝났다")


async def _cancel(environment: ForkEnvironment, halt: Halt | None) -> BaseException:
    task = asyncio.create_task(environment.exec("python resume.py", halt=halt))
    await asyncio.sleep(0)
    task.cancel()
    try:
        await task
    except BaseException as exc:
        return exc
    raise AssertionError("취소한 명령이 끝났다")


def _check_cancelled_command_is_halted(root: Path) -> list[str]:
    """A command given halt stops inside the container on cancel and is verified, as with
    `HaltOnCancel`, so a timed-out fork's harness does not run on into grading."""
    out: list[str] = []
    env = _HangingEnv(halt_exit=0)
    raised = asyncio.run(_cancel(ForkEnvironment(env), Halt(depth=1)))  # type: ignore[arg-type]
    if not isinstance(raised, asyncio.CancelledError):
        out.append(f"멈춘 뒤 취소가 그대로 오르지 않았다: {raised!r}")
    (command, _), (halt, user) = env.calls
    token = command.split('"')[1].split()[1]
    if (
        not command.startswith(f'echo "$$ {token}" > {PID_PATH}')
        or "python resume.py" not in command
    ):
        out.append(f"명령이 자기 PID 를 남기게 감싸지지 않았다: {command!r}")
    if user != "root" or f'"$SEEN" != "{token}"' not in halt or "-lt 1 ]" not in halt:
        out.append(f"그 명령을 root 로 깊이 1 까지 멈추지 않았다: {user}, {halt[:80]!r}")

    env = _HangingEnv(halt_exit=1)
    raised = asyncio.run(_cancel(ForkEnvironment(env), Halt()))  # type: ignore[arg-type]
    if not isinstance(raised, HaltError):
        out.append(f"멈추지 못했는데 HaltError 가 아니다: {raised!r}")

    env = _HangingEnv(halt_exit=0)
    raised = asyncio.run(_cancel(ForkEnvironment(env), None))  # type: ignore[arg-type]
    if not isinstance(raised, asyncio.CancelledError) or len(env.calls) != 1:
        out.append(f"halt 없는 명령을 건드렸다: {env.calls}")
    if env.calls[0][0] != "python resume.py":
        out.append(f"halt 없는 명령을 감쌌다: {env.calls[0][0]!r}")
    return out


def _check_fork_declares_what_the_forked_harnesses_declare() -> list[str]:
    """The fork declares the skills and MCP the continued harness declares, or harbor's capability
    check rejects such tasks."""
    from harbor.agents.installed.mini_swe_agent import MiniSweAgent

    failures = []
    for harness in (Terminus2, MiniSweAgent):
        for field in ("skills", "mcp_servers"):
            if getattr(harness.capabilities, field) and not getattr(ForkAgent.capabilities, field):
                failures.append(f"{harness.__name__} 의 {field} 를 ForkAgent 가 선언하지 않음")
    return failures


def main() -> int:
    tmux_session.asyncio = _NoWait()  # type: ignore[attr-defined]
    failures: list[str] = _check_fork_declares_what_the_forked_harnesses_declare()
    for check in (
        _check_fork_runs_through,
        _check_the_runner_that_ran_is_the_harness_ref,
        _check_a_cancelled_resume_keeps_the_conversation,
        _check_original_rollout,
        _check_a_local_original_is_fetched_like_one_on_gcs,
        _check_a_relative_file_uri_is_refused,
        _check_a_plain_path_is_used_in_place,
        _check_a_base_installed_harness_is_installed_by_its_adapter,
        _check_fork_of_a_fork,
        _check_model_kwargs_follow_the_overridden_model,
        _check_summarized_fork_is_unforkable,
        _check_missing_original_is_infra,
        _check_spec_mismatch_is_recorded,
        _check_timeouts_become_timeout_error,
        _check_rejection_is_recorded,
        _check_dead_environment_is_infra,
        _check_a_task_without_tmux_gets_the_static_tmux,
        _check_cancelled_command_is_halted,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            failures += check(Path(tmp))

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print("OK: fork 를 trial 끝까지 이어 가고, 원래 기록을 옮기고, 멈춘 이유를 종류대로 남긴다")
    return 0


if __name__ == "__main__":
    sys.exit(main())
