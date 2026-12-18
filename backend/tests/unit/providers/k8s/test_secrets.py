"""Secret resource operations: create, attach an owner, delete.

Ordering and compensating failures belong to the caller (services/bench.py). These tests check
what each call sends to the API server.
"""

from contextlib import asynccontextmanager

import pytest
from kubernetes_asyncio.client.rest import ApiException

from studio.core.config import Settings
from studio.providers.k8s import KubernetesError, secrets

NAMESPACE = "benchmarks"
NAME = "run-abc123"
JOB_UID = "9c1f0e2a-this-job"


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    fixed = Settings(_env_file=None, k8s_namespace=NAMESPACE)
    monkeypatch.setattr(secrets, "get_settings", lambda: fixed)
    return fixed


class FakeCoreApi:
    def __init__(self, error: ApiException | None = None) -> None:
        self.error = error
        self.created: tuple | None = None
        self.patched: tuple | None = None
        self.deleted: tuple | None = None

    async def create_namespaced_secret(self, namespace, body):
        self._maybe_fail()
        self.created = (namespace, body)
        return body

    async def patch_namespaced_secret(self, name, namespace, body):
        self._maybe_fail()
        self.patched = (name, namespace, body)
        return body

    async def delete_namespaced_secret(self, name, namespace):
        self._maybe_fail()
        self.deleted = (name, namespace)

    def _maybe_fail(self):
        if self.error is not None:
            raise self.error


def use_core(monkeypatch, api: FakeCoreApi) -> FakeCoreApi:
    @asynccontextmanager
    async def fake(server=None):
        yield api

    monkeypatch.setattr(secrets.cluster, "core_api", fake)
    return api


async def test_values_ride_as_string_data_so_the_caller_does_not_base64(monkeypatch):
    """`data` requires base64 while the API server encodes `stringData`. If callers encoded it, a
    mistake would only show up as garbage values inside the pod."""
    api = use_core(monkeypatch, FakeCoreApi())

    await secrets.create_secret(NAME, {"OPENROUTER_API_KEY": "sk-or-x"})

    namespace, body = api.created
    assert namespace == NAMESPACE
    assert body.metadata.name == NAME
    assert body.string_data == {"OPENROUTER_API_KEY": "sk-or-x"}


async def test_a_new_secret_has_no_owner_yet(monkeypatch):
    """The owner can be attached only once the Job exists, since ownerReference needs its uid."""
    api = use_core(monkeypatch, FakeCoreApi())

    await secrets.create_secret(NAME, {"K": "v"})

    assert api.created[1].metadata.owner_references is None


async def test_labels_reach_the_secret_so_a_reaper_can_select_it(monkeypatch):
    api = use_core(monkeypatch, FakeCoreApi())

    await secrets.create_secret(NAME, {"K": "v"}, labels={"run-id": NAME})

    assert api.created[1].metadata.labels == {"run-id": NAME}


async def test_owning_a_secret_hands_its_lifetime_to_the_job(monkeypatch):
    """When the owner is deleted, k8s GC deletes this too, so the normal path needs no cleanup.

    It matches by uid, not name, so another Job with the same name does not inherit it.
    """
    api = use_core(monkeypatch, FakeCoreApi())

    await secrets.own_secret(NAME, owner_uid=JOB_UID)

    name, namespace, body = api.patched
    assert (name, namespace) == (NAME, NAMESPACE)
    owner = body["metadata"]["ownerReferences"][0]
    assert (owner["kind"], owner["name"], owner["uid"]) == ("Job", NAME, JOB_UID)


async def test_a_secret_named_apart_from_its_job_names_the_job_as_owner(monkeypatch):
    api = use_core(monkeypatch, FakeCoreApi())

    await secrets.own_secret(f"{NAME}-git", owner_uid=JOB_UID, owner_name=NAME)

    name, _, body = api.patched
    owner = body["metadata"]["ownerReferences"][0]
    assert name == f"{NAME}-git" and (owner["name"], owner["uid"]) == (NAME, JOB_UID)


async def test_deleting_a_missing_secret_is_not_an_error(monkeypatch):
    """Called on the compensation path; failing on something already gone would hide the original
    error."""
    use_core(monkeypatch, FakeCoreApi(error=ApiException(status=404, reason="Not Found")))

    await secrets.delete_secret(NAME)


async def test_other_delete_failures_are_translated(monkeypatch):
    """Swallow only 404; swallowing a permission error would look like a successful delete."""
    use_core(monkeypatch, FakeCoreApi(error=ApiException(status=403, reason="Forbidden")))

    with pytest.raises(KubernetesError):
        await secrets.delete_secret(NAME)


async def test_a_secret_can_go_to_another_namespace(monkeypatch):
    api = use_core(monkeypatch, FakeCoreApi())

    await secrets.create_secret(NAME, {"K": "v"}, namespace="scratch")

    assert api.created[0] == "scratch"
