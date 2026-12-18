"""Unit tests mirror the relative paths of `src/studio`.

The empty `__init__.py` files in subfolders keep pytest from treating `api/test_auth.py` and
`services/test_auth.py` as the same module name, which stops collection with import file mismatch.
"""

import pytest
from kubernetes_asyncio.client import rest

from demo_data import seed
from studio import main
from studio.services.task_tomls import TaskTomlSync

# A Fernet key shared by tests that mimic a deployed environment. The value means nothing.
TEST_ENCRYPTION_KEY = "2pYv5-QJPWDPunJq-zK_wWv7b6VwOE5ihjezWOOpPOw="


@pytest.fixture(autouse=True)
def demo_data(monkeypatch):
    """Start each app's volatile DB on the demo data in `demo_data.py`, not on the dev sample.

    A test of the dev sample or of a new installation sets `main.create_dev_sample` back.
    """
    monkeypatch.setattr(main, "create_dev_sample", seed)


@pytest.fixture(autouse=True)
def no_task_toml_loop(monkeypatch):
    """Keep the app from starting the task.toml sync loop.

    In API tests that set `GITHUB_TOKEN`, the loop's first cycle calls the real GitHub and is
    cancelled mid-request at app shutdown, which sometimes hung the run. Only the app's instance
    is replaced, so `test_task_tomls.py` still uses the real `TaskTomlSync`.
    """

    class NoLoop(TaskTomlSync):
        async def forever(self) -> None:
            return None

    monkeypatch.setattr(main, "TaskTomlSync", NoLoop)


@pytest.fixture(autouse=True)
def no_real_cluster(monkeypatch):
    """Keep unit tests from calling a real cluster.

    On a machine with a kubeconfig the real API would answer, and a reply that happens to match
    would pass locally and fail only in CI. Opening a connection is still allowed, because the
    session lifetime tests in cluster.py build a real ApiClient; only sending requests is blocked.
    """

    async def _refuse(*args, **kwargs):
        raise AssertionError(
            "unit test tried to call a real cluster. "
            "patch cluster.batch_api or cluster.core_api in the test"
        )

    monkeypatch.setattr(rest.RESTClientObject, "request", _refuse)
