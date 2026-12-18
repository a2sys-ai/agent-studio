"""The environment that reads span files does not share a kubernetes client with agent exec.
Run: `make test-harbor`"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import span_sources  # noqa: E402
from harbor.environments.gke import GKEEnvironment  # noqa: E402
from kubernetes import client  # noqa: E402

TRIAL = "t__aBcDeFg"


def _own_client_while_following() -> list[str]:
    """In a GKE environment it follows a copy that execs through its own `ApiClient`."""
    out: list[str] = []
    env = GKEEnvironment.__new__(GKEEnvironment)
    env._core_api = client.CoreV1Api(client.ApiClient())
    env.pod_name = "task-pod"
    closed: list[str] = []
    env._core_api.api_client.close = lambda: closed.append("agent")
    with span_sources.following(TRIAL, env):
        reader = span_sources.environment_of(TRIAL)
        if reader is not env:
            reader._core_api.api_client.close = lambda: closed.append("reader")
        if reader is env:
            out.append("span 읽기에 에이전트가 쓰는 환경을 그대로 걸었다")
        elif reader._api.api_client is env._api.api_client:
            out.append("span 읽기 환경이 에이전트 exec 와 같은 ApiClient 를 쓴다")
        elif reader.pod_name != env.pod_name:
            out.append(f"span 읽기 환경이 다른 pod 를 가리킨다: {reader.pod_name}")
        elif reader._api.api_client.configuration is not env._api.api_client.configuration:
            out.append("span 읽기 클라이언트가 환경의 접속 설정을 쓰지 않는다")
    if span_sources.environment_of(TRIAL) is not None:
        out.append("블록이 끝난 뒤에도 span 읽기 환경이 걸려 있다")
    if closed != ["reader"]:
        out.append(f"블록이 끝날 때 사본의 클라이언트만 한 번 닫혀야 한다: {closed}")
    return out


def _plain_environment_passes_through() -> list[str]:
    """An environment without a kubernetes client is followed as is."""
    env = object()
    with span_sources.following(TRIAL, env):
        reader = span_sources.environment_of(TRIAL)
    return [] if reader is env else [f"클라이언트 없는 환경을 바꿔 걸었다: {reader}"]


def main() -> int:
    failures = _own_client_while_following() + _plain_environment_passes_through()
    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print("OK: span 읽기 환경의 전용 ApiClient, 클라이언트 없는 환경 통과")
    return 0


if __name__ == "__main__":
    sys.exit(main())
