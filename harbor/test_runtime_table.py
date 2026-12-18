#!/usr/bin/env python3
"""Whether the backend's runtime table matches the facts of harbor (offline).

`RUNTIMES` in `backend/src/studio/services/runs.py` is hand-copied from harbor's code, and the
backend cannot import harbor, so this file is the only signal when the two drift apart. Most
mismatches would otherwise surface only inside a running Job, or never: a kwarg the adapter does
not declare is swallowed by `**kwargs` and the run silently uses something else.

Without harbor installed it SKIPs (exit 0). Run: python3 harbor/test_runtime_table.py
"""

import asyncio
import importlib
import inspect
import os
import pathlib
import re
import sys
import tempfile
import typing
from dataclasses import replace
from importlib.metadata import version

HERE = os.path.dirname(os.path.abspath(__file__))
# The Job image imports adapters as `agents.<module>` from `PYTHONPATH=/opt/adapter`.
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "backend", "src"))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

# Only a missing harbor counts as SKIP; paths moved by an upgrade fail the imports below.
from agents.halt_on_cancel import HaltOnCancel  # noqa: E402
from agents.pi_package_agent import PiPackageAgent  # noqa: E402
from harbor.agents.factory import AgentFactory  # noqa: E402
from harbor.agents.installed.base import BaseInstalledAgent  # noqa: E402
from harbor.agents.installed.codex import Codex  # noqa: E402
from harbor.agents.terminus_2 import Terminus2  # noqa: E402
from harbor.environments.base import ExecResult  # noqa: E402
from harbor.models.agent.context import AgentContext  # noqa: E402
from harbor.models.agent.name import AgentName  # noqa: E402

from studio.providers.llm.openai_compatible import ModelLimits  # noqa: E402
from studio.services.option_drops import (  # noqa: E402
    LITELLM_VERSION,
    installed_litellm_version,
)
from studio.services.runs import (  # noqa: E402
    GATEWAY_MODEL_PREFIX,
    HARBOR_VERSION,
    RUNTIMES,
    Runtime,
    _model_name,
)

# Distinct, uncommon values so each one can be traced to the harness settings.
PROBE_LIMITS = ModelLimits(context_window=90_001, max_output_tokens=8_001)
# Gateway model info can carry only an output cap (`_model_limits` in `services/runs.py`).
OUTPUT_ONLY_LIMITS = ModelLimits(context_window=None, max_output_tokens=8_001)

# Runtimes whose adapter writes the limits to its own settings file; that adapter's test checks it.
ADAPTER_TESTED = {
    "pi": "agents/test_pi_package.py 의 _check_models_json_limits",
    "prime-agent": "agents/test_prime_agent.py 의 _check_gateway_limits",
    "hermes": "agents/test_hermes_agent.py 의 main",
    "openclaw": "agents/test_openclaw_agent.py 의 main",
}

DOCKERFILE = pathlib.Path(HERE) / "Dockerfile"

# Adapters, and their subclasses, that read `api_key` and `user_supplied_base_url` instead of
# `ResolvedModelConnection.env`; harbor does not say which one an adapter reads.
READS_RESOLVED_VALUES = frozenset({Codex, Terminus2})

# Adapters that read the address from `agents[].env` without declaring it in `MODEL_CONNECTION`,
# where it would make upstream `Pi.run` switch providers.
READS_BASE_URL_FROM_ENV = frozenset({PiPackageAgent})

failures = []


def _our_adapter(import_path: str) -> type | None:
    """Import `module:Class` and check the file is in the image, which holds only what the
    `Dockerfile` copied."""
    module_name, _, class_name = import_path.partition(":")
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:
        failures.append(f"{name}: {import_path!r} 를 import 하지 못했다 ({exc})")
        return None
    if not hasattr(module, class_name):
        failures.append(f"{name}: {module_name!r} 에 {class_name!r} 가 없다")
        return None

    return getattr(module, class_name)


def _check_kwarg_axis(agent_class: type, kwarg: str, expected: bool, column: str) -> None:
    """Whether the table's `column` matches whether the adapter declares `kwarg` by name.

    Passing it on through `**kwargs` does not count, since such values are silently swallowed.
    """
    declared = any(
        kwarg in inspect.signature(base.__init__).parameters
        for base in agent_class.__mro__
        if "__init__" in vars(base)
    )
    if declared != expected:
        failures.append(
            f"{name}: {column} 이 {expected} 인데 "
            f"{agent_class.__name__} 은 {kwarg} 을 "
            f"{'선언한다' if declared else '선언하지 않는다'}"
        )


def _check_model_env_axis(agent_class: type) -> None:
    """Whether harbor actually leaves the key and address names the table lists in the exec
    environment; harbor drops any name it does not resolve.

    Only the field the adapter reads is checked, and the probe uses production's `_model_name`.
    A registration named like a provider harbor knows (`openai`) is probed as well.
    """
    if not runtime.model_key_env:
        return

    spec = getattr(agent_class, "MODEL_CONNECTION", None)
    if spec is None:
        # Without a resolved connection the Job pod reads the value from its own os.environ.
        if runtime.model_keys_in_agent_env:
            failures.append(
                f"{name}: {agent_class.__name__} 에 MODEL_CONNECTION 이 없어 harbor 가 이름을 "
                "옮겨 주지 않는데 model_keys_in_agent_env 가 참이다"
            )
        return

    sent = {runtime.model_key_env: "sk-under-test"}
    if runtime.model_base_url_env:
        sent[runtime.model_base_url_env] = "https://gateway.invalid/v1"

    def resolve(*names: str) -> tuple[str, str] | None:
        for env_name in names:
            if env_name in sent:
                return env_name, sent[env_name]
        return None

    probes = dict.fromkeys(
        _model_name(runtime, f"{slug}/m", slug, "https://gateway.invalid")
        for slug in ("a-user-slug", "openai")
    )
    for probe in probes:
        # Adapter overrides such as `_parse_model_name_for_connection` apply as in production.
        resolved = agent_class.resolve_model_connection_config(probe, resolve)
        if issubclass(agent_class, tuple(READS_RESOLVED_VALUES)):
            got = {runtime.model_key_env: resolved.api_key}
            if runtime.model_base_url_env:
                got[runtime.model_base_url_env] = resolved.user_supplied_base_url
            for env_name, value in sent.items():
                if got[env_name] != value:
                    failures.append(
                        f"{name}: {probe!r} 로 {env_name} 를 실어도 harbor 가 그 값을 풀지 않는다 "
                        f"(푼 값: {got[env_name]!r})"
                    )
            continue
        carried = resolved.env
        for env_name in sent:
            if env_name == runtime.model_base_url_env and issubclass(
                agent_class, tuple(READS_BASE_URL_FROM_ENV)
            ):
                continue
            # Upstream writes the address into its own settings file (openclaw), not env.
            if (
                env_name == runtime.model_base_url_env
                and spec.base_url_destination_names.get("default", "") is None
            ):
                if resolved.user_supplied_base_url != sent[env_name]:
                    failures.append(
                        f"{name}: {probe!r} 로 {env_name} 를 실어도 harbor 가 그 주소를 풀지 "
                        f"않는다 (푼 값: {resolved.user_supplied_base_url!r})"
                    )
                continue
            if env_name not in carried:
                failures.append(
                    f"{name}: {probe!r} 로 {env_name} 를 실어도 harbor 가 그 이름을 exec 환경에 "
                    f"남기지 않는다 (남긴 것: {sorted(carried)})"
                )


def _check_gateway_prefix() -> None:
    """Whether litellm resolves the gateway prefix as a provider.

    Imported here, outside the harbor SKIP block, so a moved litellm path fails instead of skipping.
    """
    try:
        from litellm.litellm_core_utils.get_llm_provider_logic import get_llm_provider

        _, provider, _, _ = get_llm_provider(model=f"{GATEWAY_MODEL_PREFIX}/m")
    except Exception as exc:
        failures.append(f"litellm 이 {GATEWAY_MODEL_PREFIX!r} 접두사를 풀지 못한다 ({exc})")
        return
    if provider != GATEWAY_MODEL_PREFIX:
        failures.append(f"litellm 이 {GATEWAY_MODEL_PREFIX!r} 접두사를 {provider!r} 로 푼다")


def _dockerfile_instructions() -> str:
    """The Dockerfile body without comment lines, so a path only mentioned in a comment fails."""
    return "\n".join(
        line
        for line in DOCKERFILE.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )


def _shipped() -> None:
    """Checks that every imported module from this directory is in the Dockerfile's COPY list.

    `sys.modules` also covers sibling modules the adapters pull in, like `agents.agent_repo`.
    """
    listed = _dockerfile_instructions()
    # Not only `agents.*`: adapters also pull in top-level modules such as `spans`.
    for module in list(sys.modules.values()):
        path = getattr(module, "__file__", None)
        if not path:
            continue
        relative = os.path.relpath(path, HERE).replace(os.sep, "/")
        if relative.startswith("../") or os.path.basename(relative).startswith("test_"):
            continue
        if relative not in listed:
            failures.append(f"{relative} 가 Dockerfile 의 COPY 목록에 없다")


def _check_kubernetes_pin() -> None:
    """Checks that the runner image's harbor install line pins kubernetes to 37.x.

    `harbor[gke]` allows versions whose `WSClient.update` can hang receiving grading output.
    """
    if not re.search(r"--with kubernetes==37\.\d+\.\d+\s", _dockerfile_instructions()):
        failures.append(
            "Dockerfile 이 kubernetes 를 37.x 로 고정하지 않는다. WSClient 상류 수정(#137)이 빠진다"
        )


def _terminus_2_limits(agent_class: type, kwargs: dict) -> dict:
    """The window size and output cap Terminus-2 asks litellm for."""
    with tempfile.TemporaryDirectory() as tmp:
        agent = agent_class(logs_dir=pathlib.Path(tmp), model_name="litellm_proxy/a/b", **kwargs)
        return {
            "context": agent._llm.get_model_context_limit(),
            "output": agent._llm.get_model_output_limit(),
        }


def _openhands_limits(agent_class: type, kwargs: dict) -> dict:
    """The two limits OpenHands passes in the run env. Intercepts exec to read that env."""
    seen: list[dict] = []

    async def capture(environment, command, env=None, **_kw):
        seen.append(dict(env or {}))
        return ExecResult(return_code=0, stdout="", stderr="")

    with tempfile.TemporaryDirectory() as tmp:
        agent = agent_class(
            logs_dir=pathlib.Path(tmp),
            model_name="openai/a/b",
            version="1.11.0",
            extra_env={"LLM_API_KEY": "sk-not-a-real-key", "LLM_BASE_URL": "https://x.invalid/v1"},
            **kwargs,
        )
        agent.exec_as_agent = capture
        asyncio.run(agent.run("probe", None, AgentContext()))
    env = next((e for e in seen if "LLM_MAX_INPUT_TOKENS" in e or "LLM_MAX_OUTPUT_TOKENS" in e), {})
    return {
        "context": int(env.get("LLM_MAX_INPUT_TOKENS", 0)) or None,
        "output": int(env.get("LLM_MAX_OUTPUT_TOKENS", 0)) or None,
    }


def _codex_limits(agent_class: type, kwargs: dict) -> dict:
    """The window size in the `config.toml` codex uploads."""
    with tempfile.TemporaryDirectory() as tmp:
        agent = agent_class(
            logs_dir=pathlib.Path(tmp), model_name="openai/a/b", version="0.118.0", **kwargs
        )
        return {"context": agent._build_effective_config(None).get("model_context_window")}


# Only fields written in the expectations are compared.
PROBES = {
    "terminus-2": (
        _terminus_2_limits,
        [
            (PROBE_LIMITS, {"context": 90_001, "output": 8_001}),
            (OUTPUT_ONLY_LIMITS, {"output": 8_001}),
        ],
    ),
    "openhands": (
        _openhands_limits,
        [
            (PROBE_LIMITS, {"context": 90_001, "output": 8_001}),
            (OUTPUT_ONLY_LIMITS, {"context": None, "output": 8_001}),
        ],
    ),
    "codex": (_codex_limits, [(PROBE_LIMITS, {"context": 90_001})]),
}


def _check_limit_binding_reaches(agent_class: type) -> None:
    """Builds the harness with the kwargs the binding produced and checks the values reach the final
    settings.

    A runtime producing kwargs with no check here fails, so a new binding cannot skip it.
    """
    binding = RUNTIMES[name].limit_binding
    if binding is None or not binding.apply(PROBE_LIMITS).kwargs:
        return
    if name in ADAPTER_TESTED:
        return
    if name not in PROBES:
        failures.append(f"{name}: 결속 kwargs 가 하네스 설정에 닿는지 보는 검사가 없다")
        return
    probe, cases = PROBES[name]
    for limits, expected in cases:
        try:
            got = probe(agent_class, binding.apply(limits).kwargs)
        except Exception as exc:  # an upstream change breaking the build counts as unreached
            failures.append(
                f"{name}: {limits} 의 결속 kwargs 로 하네스를 만들지 못했다: "
                f"{type(exc).__name__}: {exc}"
            )
            continue
        compared = {key: got.get(key) for key in expected}
        if compared != expected:
            failures.append(
                f"{name}: {limits} 의 결속 kwargs 가 하네스 설정에 닿지 않았다: "
                f"{compared} ({expected} 여야 한다)"
            )


OPTION_TYPES = {"string": str, "integer": int, "number": float}
# A run option with one of these names would collide with the table's value on one key.
TABLE_KWARGS = {"version", "entry_file", "agent_subdir", "config_specs"}


def _check_options(agent_class: type) -> None:
    """Whether the table's `options` match the names, types and choices declared by the adapter's
    `options_model`.

    Some adapters block `reasoning_effort` through `capabilities` even when the field exists.
    """
    if not runtime.options:
        return
    model = getattr(agent_class, "options_model", None)
    if model is None:
        failures.append(
            f"{name}: options 가 있는데 {agent_class.__name__} 은 options_model 이 없다"
        )
        return
    taken = set(runtime.fixed_agent_kwargs) | TABLE_KWARGS
    if runtime.limit_binding is not None:
        taken |= set(runtime.limit_binding.apply(PROBE_LIMITS).kwargs)
    for option in runtime.options:
        if option.numeric and option.type != "string":
            failures.append(f"{name}: 옵션 {option.name} 은 numeric 인데 문자열 옵션이 아니다")
        # Agents installed in the task container bring their own LiteLLM, so this may be wrong.
        if option.via_litellm and issubclass(agent_class, BaseInstalledAgent):
            failures.append(
                f"{name}: 옵션 {option.name} 이 via_litellm 인데 {agent_class.__name__} 은 "
                "task 컨테이너에 깔린다"
            )
        if option.name in taken:
            failures.append(f"{name}: 옵션 {option.name} 이 표의 다른 칸이 싣는 kwarg 와 겹친다")
        field = model.model_fields.get(option.name)
        if field is None:
            failures.append(f"{name}: {model.__name__} 에 옵션 {option.name} 이 없다")
            continue
        # The screen shows it as `Default (<value>)`, so it must equal harbor's default.
        if option.default != (None if field.default is None else str(field.default)):
            failures.append(
                f"{name}: 옵션 {option.name} 의 default {option.default} 가 harbor 의 "
                f"{field.default} 와 다르다"
            )
        if option.name == "reasoning_effort" and not agent_class.capabilities.reasoning_effort:
            failures.append(f"{name}: {agent_class.__name__} 은 reasoning_effort 를 받지 않는다")
        declared = [arg for arg in typing.get_args(field.annotation) or (field.annotation,)]
        declared = [arg for arg in declared if arg is not type(None)]
        literal = [arg for arg in declared if typing.get_origin(arg) is typing.Literal]
        if literal:
            values = set(typing.get_args(literal[0]))
            if option.type != "string" or set(option.choices) != values:
                failures.append(
                    f"{name}: 옵션 {option.name} 의 선택지 {option.choices} 가 harbor 의 "
                    f"{sorted(values)} 와 다르다"
                )
        elif OPTION_TYPES[option.type] not in declared:
            failures.append(
                f"{name}: 옵션 {option.name} 은 {option.type} 인데 harbor 는 {field.annotation} 로 "
                "선언한다"
            )
        elif option.choices and option.type != "string":
            failures.append(f"{name}: 옵션 {option.name} 은 문자열이 아닌데 선택지가 있다")


def _takes_version_kwarg(agent_class: type) -> bool:
    """Whether an installed class keeps the `version` kwarg; dropping it counts as no."""
    with tempfile.TemporaryDirectory() as tmp:
        try:
            agent = agent_class(
                logs_dir=pathlib.Path(tmp), model_name="openai/probe", version="probe"
            )
        except ValueError:
            return False
        return agent.version() == "probe"


def _version_axis_problem(runtime: Runtime, agent_class: type) -> str | None:
    """The reason when `takes_version` does not match whether the installed class actually accepts
    the `version` kwarg.

    Lines installing from a repo have a commit as their version and never pass `version`.
    """
    if runtime.requires_repo:
        if runtime.takes_version:
            return "레포에서 까는 줄인데 takes_version 이 참이다. 판본은 commit 으로 정해진다"
        return None
    if not issubclass(agent_class, BaseInstalledAgent):
        return None
    takes = _takes_version_kwarg(agent_class)
    if takes and not runtime.takes_version:
        return f"{agent_class.__name__} 은 version kwarg 를 받는데 takes_version 이 거짓이다"
    if runtime.takes_version and not takes:
        return f"{agent_class.__name__} 은 version kwarg 를 거절하는데 takes_version 이 참이다"
    return None


def _check_dropped_version() -> None:
    """Whether a constructor that accepts and drops `version` counts as not accepting the
    version."""

    class DropsVersion(Codex):
        def __init__(self, *args: typing.Any, version: str | None = None, **kwargs: typing.Any):
            super().__init__(*args, **kwargs)

    if _takes_version_kwarg(DropsVersion):
        failures.append("version 을 받고 버리는 생성자를 판본을 받는 것으로 본다")


def _check_version_axis_rejects(runtime: Runtime, agent_class: type) -> None:
    """Whether turning on `takes_version` for a line with no choosable version is caught as a
    failure."""
    if _version_axis_problem(replace(runtime, takes_version=True), agent_class) is None:
        failures.append(
            f"판본을 고를 수 없는 {runtime.agent} 에 takes_version 을 켠 줄을 잡지 못한다"
        )


for name, runtime in RUNTIMES.items():
    # An empty name is filled from the deployment setting `HARBOR_AGENT`, not this table.
    if not runtime.agent:
        if runtime.takes_version:
            failures.append(f"{name}: 이름을 비운 줄은 판본 kwarg 를 받을 수 없다")
        continue

    if ":" in runtime.agent:
        agent_class = _our_adapter(runtime.agent)
        if agent_class is None:
            continue
    elif runtime.agent not in AgentName.values():
        failures.append(f"{name}: {runtime.agent!r} 이 AgentName 값도 import 경로도 아니다")
        continue
    else:
        agent_class = AgentFactory.get_agent_class(AgentName(runtime.agent))

    _check_kwarg_axis(agent_class, "entry_file", runtime.takes_entry_file, "takes_entry_file")
    _check_kwarg_axis(agent_class, "config_specs", runtime.takes_config_specs, "takes_config_specs")
    _check_limit_binding_reaches(agent_class)
    _check_options(agent_class)
    # A renamed kwarg swallowed by `**kwargs` would silently drop `agent/messages.json`.
    for kwarg in runtime.fixed_agent_kwargs:
        _check_kwarg_axis(agent_class, kwarg, True, "fixed_agent_kwargs")
    _check_model_env_axis(agent_class)

    installed = issubclass(agent_class, BaseInstalledAgent)
    if runtime.takes_version and not installed:
        failures.append(
            f"{name}: takes_version 이 참인데 {agent_class.__name__} 은 "
            "BaseInstalledAgent 가 아니어서 version kwarg 를 받지 않는다"
        )
    # Otherwise the agent keeps calling the model in the task container while grading runs.
    if installed and not issubclass(agent_class, HaltOnCancel):
        failures.append(f"{name}: {agent_class.__name__} 이 HaltOnCancel 을 상속하지 않는다")
    # A wrong value either blocks the model host for the agent or needlessly widens the task pod.
    if runtime.calls_model_in_task != installed:
        failures.append(
            f"{name}: calls_model_in_task 가 {runtime.calls_model_in_task} 인데 "
            f"{agent_class.__name__} 은 BaseInstalledAgent 여부가 {installed} 다"
        )
    if (problem := _version_axis_problem(runtime, agent_class)) is not None:
        failures.append(f"{name}: {problem}")
    if name in ("browsecomp-plus-parity-agent", "pi"):
        _check_version_axis_rejects(runtime, agent_class)


def _check_option_pins() -> None:
    """Checks that `HARBOR_VERSION` and the server's LiteLLM version match the runner's."""
    instructions = _dockerfile_instructions()
    if f'"harbor[gke]=={HARBOR_VERSION}"' not in instructions:
        failures.append(f"Dockerfile 의 harbor 판이 HARBOR_VERSION {HARBOR_VERSION} 과 다르다")
    if version("harbor") != HARBOR_VERSION:
        failures.append(
            f"깔린 harbor {version('harbor')} 가 HARBOR_VERSION {HARBOR_VERSION} 과 다르다"
        )
    if f"--with litellm=={LITELLM_VERSION}" not in instructions:
        failures.append(
            f"Dockerfile 이 litellm 을 LITELLM_VERSION {LITELLM_VERSION} 로 고정하지 않는다"
        )
    if installed_litellm_version() != LITELLM_VERSION:
        failures.append(
            f"서버의 litellm {installed_litellm_version()} 이 "
            f"LITELLM_VERSION {LITELLM_VERSION} 과 다르다"
        )


_check_dropped_version()
_shipped()
_check_gateway_prefix()
_check_kubernetes_pin()
_check_option_pins()

if failures:
    for line in failures:
        print(f"FAIL: {line}")
    sys.exit(1)

checked = ", ".join(name for name, runtime in RUNTIMES.items() if runtime.agent)
print(
    "OK: 이름 해석, 이미지 적재, 진입 파일 축, 한도 결속이 하네스 설정에 닿음, 판본 kwarg, "
    "모델 env 이름 일치, task 컨테이너 에이전트의 HaltOnCancel 상속, 모델 호출 위치, "
    "실행 옵션의 이름, 타입, 선택지, "
    "kubernetes 37 고정"
    f" ({checked})"
)
