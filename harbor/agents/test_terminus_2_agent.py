#!/usr/bin/env python3
"""Offline test that the terminus-2 runtime runs on the adapter that records response ids.

The adapter keeps the upstream name so run records and fork recognize the original trial. The
response id rule is tested in `backend/tests/unit/fork/test_terminus_2.py`.
"""

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend" / "src"))

try:
    import harbor  # noqa: F401
except ImportError as exc:  # pragma: no cover - harbor not installed in the dev environment
    print(f"SKIP: harbor 가 없습니다 ({exc})")
    sys.exit(0)

from dataclasses import replace  # noqa: E402

from harbor.agents.factory import AgentFactory  # noqa: E402
from harbor.agents.terminus_2 import Terminus2
from harbor.models.trial.config import AgentConfig  # noqa: E402

from agents import terminus_2_agent  # noqa: E402
from agents.terminus_2_agent import BASE_URL_ENV, KEY_ENV, Terminus2Agent  # noqa: E402
from studio.fork.harnesses.terminus_2 import Terminus2WithResponseIds  # noqa: E402
from studio.services.runs import RUNTIMES, _model_name  # noqa: E402


def _check_gateway_preflight() -> list[str]:
    """Preflight passes and picks values with the model name and env Studio gives a gateway run."""
    runtime = RUNTIMES["terminus-2"]
    model = _model_name(runtime, "a-user-slug/m", "a-user-slug", "https://gateway.invalid")
    env = {runtime.model_key_env: "sk-not-a-real-key", runtime.model_base_url_env: "https://gw/v1"}
    failures = []
    if (runtime.model_key_env, runtime.model_base_url_env) != (KEY_ENV, BASE_URL_ENV):
        failures.append(f"Runtime 표의 키와 주소 이름이 어댑터와 다르다: {runtime!r}")
    try:
        AgentFactory.run_preflight(AgentConfig(name=runtime.agent, model_name=model, env=env))
    except Exception as exc:  # noqa: BLE001
        failures.append(f"게이트웨이 실행이 preflight 에서 멈춘다: {type(exc).__name__}: {exc}")

    def resolve(*names: str) -> tuple[str, str] | None:
        return next(((name, env[name]) for name in names if name in env), None)

    connection = Terminus2Agent.resolve_model_connection_config(model, resolve)
    if connection.api_key != env[KEY_ENV]:
        failures.append("게이트웨이 키를 고르지 않는다")
    if connection.execution_base_url != env[BASE_URL_ENV]:
        failures.append(f"게이트웨이 주소를 고르지 않는다: {connection.execution_base_url!r}")
    return failures


def _check_static_tmux() -> list[str]:
    """Static tmux is set up before upstream setup. Upload rules are in `test_static_tools.py`."""
    calls = []

    async def ensure(environment, name):
        calls.append(("ensure", name))

    async def upstream_setup(self, environment):
        calls.append(("upstream",))

    originals = terminus_2_agent.ensure_static_tool, Terminus2.setup
    terminus_2_agent.ensure_static_tool, Terminus2.setup = ensure, upstream_setup
    try:
        asyncio.run(Terminus2Agent.setup(object.__new__(Terminus2Agent), object()))
    finally:
        terminus_2_agent.ensure_static_tool, Terminus2.setup = originals
    if calls != [("ensure", "tmux"), ("upstream",)]:
        return [f"준비 순서가 정적 tmux 다음 상류가 아니다: {calls}"]
    return []


def main() -> int:
    failures = []
    module, name = RUNTIMES["terminus-2"].agent.split(":")
    if (module, name) != (Terminus2Agent.__module__, Terminus2Agent.__name__):
        failures.append(f"Runtime 표의 terminus-2 가 이 어댑터가 아니다: {module}:{name}")
    if not issubclass(Terminus2Agent, Terminus2WithResponseIds):
        failures.append("어댑터가 응답 id 를 싣는 클래스를 상속하지 않는다")
    if Terminus2Agent.name() != Terminus2.name():
        failures.append(f"어댑터 이름이 상류와 다르다: {Terminus2Agent.name()!r}")
    ours = Terminus2Agent.MODEL_CONNECTION
    upstream = Terminus2.MODEL_CONNECTION
    if replace(ours, agent_provider_access=upstream.agent_provider_access) != upstream:
        failures.append("어댑터의 MODEL_CONNECTION 이 후보 이름 밖에서도 상류와 다르다")
    access, upstream_access = ours.agent_provider_access, upstream.agent_provider_access
    if access.api_key_candidate_names != [KEY_ENV, *upstream_access.api_key_candidate_names]:
        failures.append(f"키 후보가 게이트웨이 이름 뒤에 상류 이름이 아니다: {access!r}")
    if access.base_url_candidate_names != [BASE_URL_ENV, *upstream_access.base_url_candidate_names]:
        failures.append(f"주소 후보가 게이트웨이 이름 뒤에 상류 이름이 아니다: {access!r}")
    failures += _check_gateway_preflight()
    failures += _check_static_tmux()
    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print(
        "OK: Runtime 표의 terminus-2 어댑터, 상류 이름, 게이트웨이 이름을 더한 연결과 preflight, "
        "정적 tmux 올리기"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
