"""Creates Secret resources, attaches owners and deletes them, one API call per function.

Ordering with Jobs and undo on failure belong to the caller (`services/bench.py`).
"""

from kubernetes_asyncio.client import V1ObjectMeta, V1Secret

from studio.core.config import get_settings
from studio.providers.k8s import cluster


@cluster.translates_api_errors
async def create_secret(
    name: str,
    data: dict[str, str],
    *,
    labels: dict[str, str] | None = None,
    namespace: str | None = None,
    server: cluster.ApiServer | None = None,
) -> None:
    """Create one Secret, with no owner yet.

    Values go in `string_data`, which the API server encodes. `own_secret` attaches the owner once
    the owner's uid exists.
    """
    async with cluster.core_api(server) as core:
        await core.create_namespaced_secret(
            _namespace(namespace),
            V1Secret(
                metadata=V1ObjectMeta(name=name, labels=labels),
                string_data=data,
            ),
        )


@cluster.translates_api_errors
async def own_secret(
    name: str,
    *,
    owner_uid: str,
    owner_name: str | None = None,
    owner_api_version: str = "batch/v1",
    owner_kind: str = "Job",
    namespace: str | None = None,
    server: cluster.ApiServer | None = None,
) -> None:
    """Hand this Secret's lifetime to a Job, so garbage collection deletes it with the Job.

    The reference matches by `uid`, so a later Job reusing the name does not claim it. Pass
    `owner_name` when the Job is named differently, and `owner_api_version` and `owner_kind` for a
    StatefulSet.
    """
    async with cluster.core_api(server) as core:
        await core.patch_namespaced_secret(
            name,
            _namespace(namespace),
            {
                "metadata": {
                    "ownerReferences": [
                        {
                            "apiVersion": owner_api_version,
                            "kind": owner_kind,
                            "name": owner_name or name,
                            "uid": owner_uid,
                        }
                    ]
                }
            },
        )


async def delete_secret(
    name: str, *, namespace: str | None = None, server: cluster.ApiServer | None = None
) -> None:
    """Delete a Secret; nothing to do if it is already gone.

    Only 404 is swallowed, so a compensation path does not hide the original failure and a
    permission error does not look like a done delete.
    """
    try:
        await _delete(name, namespace, server)
    except cluster.KubernetesError as exc:
        if exc.status != 404:
            raise


@cluster.translates_api_errors
async def _delete(name: str, namespace: str | None, server: cluster.ApiServer | None) -> None:
    async with cluster.core_api(server) as core:
        await core.delete_namespaced_secret(name, _namespace(namespace))


def _namespace(given: str | None) -> str:
    return given if given is not None else get_settings().k8s_namespace
