from dataclasses import dataclass

from aiohttp import ClientError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.config import IN_CLUSTER, Settings
from studio.core.errors import ValidationFailed
from studio.database.tables import User
from studio.providers import k8s
from studio.providers.gcp import adc

UNKNOWN_CLUSTER = (
    "This execution cluster cannot be used on this server. "
    "Ask an Admin to change the execution cluster."
)
UNKNOWN_CLUSTER_CHOICE = (
    "This execution cluster cannot be used on this server. Choose one from the list."
)

CLOUD_PLATFORM_SCOPE = "https://www.googleapis.com/auth/cloud-platform"

_credentials: object | None = None


class UnknownCluster(Exception):
    pass


class TokenUnavailable(ClientError):
    """No Google token could be obtained. Callers treat it like an unreachable cluster."""


@dataclass(frozen=True)
class Target:
    name: str
    server: k8s.ApiServer | None  # None when in-cluster
    harbor_gke_project: str
    harbor_gke_region: str
    harbor_gke_cluster: str
    max_total_concurrent_trials: int


async def google_token() -> str:
    """Bearer token to present to another cluster's API server."""
    global _credentials
    _credentials, token = await adc.bearer_token(
        _credentials, CLOUD_PLATFORM_SCOPE, TokenUnavailable
    )
    return token


def names(settings: Settings) -> list[str]:
    return [IN_CLUSTER, *(cluster.name for cluster in settings.execution_clusters)]


def target(settings: Settings, name: str) -> Target:
    if name == IN_CLUSTER:
        return Target(
            name=IN_CLUSTER,
            server=None,
            harbor_gke_project=settings.harbor_gke_project,
            harbor_gke_region=settings.harbor_gke_region,
            harbor_gke_cluster=settings.harbor_gke_cluster,
            max_total_concurrent_trials=settings.max_total_concurrent_trials,
        )
    for listed in settings.execution_clusters:
        if listed.name == name:
            return Target(
                name=name,
                server=k8s.ApiServer(host=listed.endpoint, token=google_token),
                harbor_gke_project=listed.harbor_gke_project,
                harbor_gke_region=listed.harbor_gke_region,
                harbor_gke_cluster=listed.harbor_gke_cluster,
                max_total_concurrent_trials=listed.max_total_concurrent_trials,
            )
    raise UnknownCluster(name)


async def for_account(session: AsyncSession, email: str, settings: Settings) -> str:
    """The account's cluster, or the deployment's default when none is set or no row exists.

    If the set name was later dropped from the deployment's list, this refuses rather than
    sending the run to another cluster.
    """
    chosen = await session.scalar(select(User.cluster).where(User.email == email))
    name = chosen or settings.default_execution_cluster
    if name not in names(settings):
        raise ValidationFailed(UNKNOWN_CLUSTER, code="unknown_cluster")
    return name
