"""Task definitions: one dataset task's content, kept apart from runs and the catalog lists."""

import logging
from typing import Annotated

from fastapi import APIRouter, Query

from studio.api.agents import GitHub
from studio.api.catalog import REGISTRY_UNAVAILABLE, Registry
from studio.api.deps import CurrentUser
from studio.core.errors import BadGateway, NotFound
from studio.models.task import TaskDefinition
from studio.providers.github import GitHubError, GitHubRateLimitedWithoutToken
from studio.providers.harbor.registry import HarborRegistryError
from studio.services.tasks import TaskNotFound, read_task_definition

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/tasks", tags=["tasks"])

DEFINITION_UNAVAILABLE = "Could not load the task definition. Try again in a moment."
GITHUB_RATE_LIMITED_WITHOUT_TOKEN = (
    "The GitHub request limit was exceeded. Try again in a moment, or contact an Admin."
)

Name = Annotated[str, Query(min_length=1, max_length=300)]


@router.get("")
async def show(
    dataset: Name, version: Name, task: Name, registry: Registry, github: GitHub, _user: CurrentUser
) -> TaskDefinition:
    """The task's problem statement, test list and reference solution.

    The dataset and version come from the run record. The version may have left the registry,
    so the response also says which version was used instead.
    """
    try:
        return await read_task_definition(registry, github, dataset, version, task)
    except TaskNotFound as exc:
        raise NotFound(str(exc)) from exc
    except HarborRegistryError as exc:
        raise BadGateway(REGISTRY_UNAVAILABLE, code="registry_unavailable") from exc
    except GitHubRateLimitedWithoutToken as exc:
        # The screen only names the limit; what to change is for whoever runs the server.
        logger.warning(
            "GitHub's hourly limit for requests without a token is used up. "
            "Set GITHUB_TOKEN to raise the limit."
        )
        raise BadGateway(
            GITHUB_RATE_LIMITED_WITHOUT_TOKEN, code="github_rate_limited_without_token"
        ) from exc
    except GitHubError as exc:
        raise BadGateway(DEFINITION_UNAVAILABLE, code="task_definition_unavailable") from exc
