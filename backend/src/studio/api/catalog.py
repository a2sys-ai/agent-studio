"""The two lists the experiment form picks from: models and datasets.

Both proxy their source (providers, the harbor registry); a stored copy would need updating as
sources grow.
"""

import logging
from collections import Counter
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request

from studio.api.api_keys import get_llm_client
from studio.api.deps import (
    DATASET_ADMIN_ONLY,
    CurrentUser,
    DatasetAdmin,
    Session,
    is_dataset_admin,
)
from studio.core.config import RuntimeModel, Settings, get_settings
from studio.core.errors import BadGateway, Forbidden, NotFound, ValidationFailed
from studio.database.tables import DatasetProfile
from studio.models.api_key import PROVIDER_PATTERN
from studio.models.catalog import (
    VERIFIER_MODEL_DATASETS,
    CategoryCount,
    DatasetBest,
    DatasetPinUpdate,
    DatasetProfileRead,
    DatasetProfileUpdate,
    DatasetPublicationRead,
    DatasetPublicationUpdate,
    DatasetRead,
    DatasetSource,
    DatasetStats,
    DatasetTask,
    DatasetTaskSummary,
    ModelRead,
    TaskEnvironment,
    TaskRun,
    UnrunnableCode,
)
from studio.models.scoring import SCORING_METHODS, score_config
from studio.providers.github import GitHubError
from studio.providers.harbor.registry import (
    Dataset,
    HarborRegistryClient,
    HarborRegistryError,
    PackageDataset,
    PackageVersionNotFound,
    phase_network_mode,
)
from studio.providers.llm.openai_compatible import (
    LlmClient,
    LlmEndpointUnknown,
    LlmKeyRejected,
    LlmProviderError,
    points_at_its_official_api,
    points_at_openrouters_own_api,
)
from studio.providers.llm.openrouter import OpenRouterClient, OpenRouterError
from studio.services import datasets as dataset_profiles
from studio.services.api_keys import decrypt_api_key, find_api_key
from studio.services.task_tomls import (
    package_tasks_without_image,
    stored_task_tomls,
    tasks_never_run,
    tasks_without_image,
)

router = APIRouter(prefix="/api", tags=["catalog"])

logger = logging.getLogger(__name__)

MODELS_UNAVAILABLE = "Could not read the provider's model list. Try again in a moment."
KEY_REJECTED = (
    "The provider rejected the registered API key. Check the key in User Settings and register "
    "it again."
)
REGISTRY_UNAVAILABLE = "The dataset registry could not be reached. Try again in a moment."
DATASET_NOT_FOUND = "This dataset version could not be found. Open the dataset again from the list."
# Why an entry in the admin's full list cannot run. Shown as-is in the screen's tooltip.
IMAGE_MISSING_UNRUNNABLE = "This dataset cannot run in this environment. Choose another dataset."
UNRUNNABLE_REASONS: dict[UnrunnableCode, str] = {
    "image_missing": IMAGE_MISSING_UNRUNNABLE,
}
REGISTRY_NOT_PINNABLE = (
    "Registry datasets are published per version. Publish that version from All registry."
)
VERSION_NOT_FOUND = "That version was not found. Check the version and try again."


class VersionNotFound(ValidationFailed):
    """The version asked to pin does not exist.

    Kept apart from `validation_failed` because the screen shows its own sentence for this code in
    the user's language (`actionFailure` in `frontend`), and the fix is the version typed in.
    """

    code = "version_not_found"


def get_openrouter_client(request: Request) -> OpenRouterClient:
    """One client, built at lifespan, shared by every request."""
    return request.app.state.openrouter


def get_registry_client(request: Request) -> HarborRegistryClient:
    """One client holding the fetched registry, so the 14MB file is not refetched per request."""
    return request.app.state.harbor_registry


OpenRouter = Annotated[OpenRouterClient, Depends(get_openrouter_client)]
Registry = Annotated[HarborRegistryClient, Depends(get_registry_client)]
Llm = Annotated[LlmClient, Depends(get_llm_client)]
# The provider name of a saved key. Validated with the same rule as api_keys.
Provider = Annotated[str, Query(pattern=PROVIDER_PATTERN, max_length=50)]


@router.get("/models")
async def list_models(
    provider: Provider, openrouter: OpenRouter, llm: Llm, request: Request, user: CurrentUser
) -> list[ModelRead]:
    """Models selectable for this provider.

    Public OpenRouter lists models with prices without a key. Other providers read the
    OpenAI-compatible list at their address with the user's saved key, and prices come only from
    the gateway's model info; official endpoints and gateways without it leave prices empty.
    Those other providers return an empty list with no key or an unknown endpoint, and the screen
    falls back to manual entry.
    """
    # Read only the key and close, so the connection is not held while waiting on the provider.
    async with request.app.state.session_factory() as session:
        key = await find_api_key(session, user.email, provider)
    # Decide by destination, not name: a gateway registered as openrouter must not get the public
    # list, or its runs fail in the Job pod. No key at all also lands here.
    if points_at_openrouters_own_api(provider, key.base_url if key else None):
        try:
            models = await openrouter.list_models()
        except OpenRouterError as exc:
            raise BadGateway(MODELS_UNAVAILABLE, code="models_unavailable") from exc
        return [
            ModelRead(
                id=model.id,
                prompt_usd_per_million=model.prompt_usd_per_million,
                completion_usd_per_million=model.completion_usd_per_million,
            )
            for model in models
        ]

    if key is None:
        return []
    api_key = decrypt_api_key(key.key_ciphertext)
    try:
        ids = await llm.list_models(provider, api_key, base_url=key.base_url)
    except LlmEndpointUnknown:
        # Names that cannot be saved without base_url never get here; if one does, it has no list.
        return []
    except LlmKeyRejected as exc:
        # Not an upstream outage: the saved key is dead, and the fix is in settings.
        raise ValidationFailed(KEY_REJECTED, code="stored_api_key_rejected") from exc
    except LlmProviderError as exc:
        raise BadGateway(MODELS_UNAVAILABLE, code="models_unavailable") from exc
    # Context window and prices come from the gateway's model info; without it only those columns
    # are empty.
    infos = {}
    if not points_at_its_official_api(provider, key.base_url):
        try:
            infos = await llm.model_infos(provider, api_key, base_url=key.base_url)
        except LlmProviderError:
            infos = {}
    return [
        ModelRead(
            id=id,
            prompt_usd_per_million=_per_million(infos[id].input_cost_per_token)
            if id in infos
            else None,
            completion_usd_per_million=_per_million(infos[id].output_cost_per_token)
            if id in infos
            else None,
            max_input_tokens=infos[id].max_input_tokens if id in infos else None,
        )
        for id in ids
    ]


def _per_million(per_token: float | None) -> float | None:
    """Per-token price to per-1M-token. 0 means free, so it is not folded into None."""
    return None if per_token is None else per_token * 1_000_000


@router.get("/studio-models")
async def list_studio_models(
    llm: Llm, settings: Annotated[Settings, Depends(get_settings)], _user: CurrentUser
) -> list[ModelRead]:
    """Gateway models callable with the studio key.

    Studio pays for these calls, so user keys are not consulted. Without the key the list is
    empty and the screen falls back to manual entry.
    """
    if not settings.verifier_api_key:
        return []
    # verifier_base_url is the SDK address up to `/v1`; this client appends `/v1/models`.
    base_url = settings.verifier_base_url.rstrip("/").removesuffix("/v1")
    try:
        ids = await llm.list_models("litellm", settings.verifier_api_key, base_url=base_url)
    except LlmEndpointUnknown:
        # No address configured (the SDK default is used). Nowhere to ask, so fall back to manual.
        return []
    except (LlmKeyRejected, LlmProviderError) as exc:
        # Key and address are deployment settings the user cannot fix; treat like an outage.
        raise BadGateway(MODELS_UNAVAILABLE, code="models_unavailable") from exc
    return [
        ModelRead(id=id, prompt_usd_per_million=None, completion_usd_per_million=None) for id in ids
    ]


@router.get("/runtime-models")
async def list_runtime_models(
    settings: Annotated[Settings, Depends(get_settings)], _user: CurrentUser
) -> list[RuntimeModel]:
    """Model choices and per-model efforts for slots called with Claude or Codex credentials.

    Returns the `runtime_models` setting as-is. These are only screen choices; saving accepts
    values outside this list.
    """
    return settings.runtime_models


@router.get("/datasets")
async def list_datasets(
    registry: Registry, request: Request, user: CurrentUser, all: bool = False
) -> list[DatasetRead]:
    """Published (name, version) pairs. Admins pass `all` to also get unpublished and unrunnable
    entries.

    Names with '/' come from the Hub only (`_listed_source`). On a deployment that cannot build
    task images, an entry none of whose tasks declares an image cannot run, and one where only some
    do is listed with how many cannot (`_without_image`). On any deployment, so do tasks that run
    nowhere (`tasks_never_run`). The tasks lookup still answers for entries that cannot run.
    """
    if all and not is_dataset_admin(user):
        raise Forbidden(DATASET_ADMIN_ONLY, code="dataset_admin_only")
    await _publish_defaults_once(request, registry)
    # Read only the descriptions and close, so the connection is not held during the fetch.
    async with request.app.state.session_factory() as session:
        profiles = await dataset_profiles.list_profiles(session)
        publications = await dataset_profiles.list_publications(session)
    candidates = []
    for source, latest in await _datasets(registry):
        version = _listed_version(source, latest, profiles)
        publication = publications.get((latest.name, version))
        if not all and not publication:
            continue
        shown = latest
        if version != latest.version:
            shown = await _pinned(registry, source, latest.name, version)
            if shown is None:
                continue
        candidates.append((source, latest, shown, publication))
    without_image = await _without_image(
        registry, request, [shown for _s, _l, shown, _p in candidates]
    )
    listed = []
    for source, latest, shown, publication in candidates:
        task_count = len(shown.task_names)
        unrunnable_tasks = len(without_image.get((shown.name, shown.version), ()))
        code: UnrunnableCode | None = (
            "image_missing" if task_count and unrunnable_tasks >= task_count else None
        )
        if not all and code is not None:
            continue
        profile = profiles.get(latest.name)
        listed.append(
            DatasetRead(
                name=shown.name,
                version=shown.version,
                latest_version=latest.version,
                task_count=task_count,
                source=source,
                runnable=code is None,
                unrunnable_reason=None if code is None else UNRUNNABLE_REASONS[code],
                unrunnable_code=code,
                unrunnable_task_count=unrunnable_tasks if code is None else 0,
                registry_description=shown.description if isinstance(shown, Dataset) else "",
                takes_verifier_model=shown.name in VERIFIER_MODEL_DATASETS,
                scoring=score_config(shown.name),
                scoring_method=SCORING_METHODS.get(shown.name),
                title=profile.title if profile else "",
                description=profile.description if profile else "",
                recommended_use=profile.recommended_use if profile else "",
                note=profile.note if profile else "",
                published=publication is not None,
                published_by=publication.published_by if publication else None,
                published_at=publication.published_at if publication else None,
            )
        )
    return listed


def _listed_source(source: DatasetSource, name: str) -> bool:
    """Whether an entry is listed from this source. harbor 0.25.0 resolves a name with '/' as a Hub
    package (`DatasetConfig.is_package`), so registry.json names with '/' are listed from the Hub
    (`HarborRegistryClient.list_package_datasets`), and custom repository entries with one are left
    out, since harbor refuses `repo` with such a name."""
    return source == "hub" or "/" not in name


async def _without_image(
    registry: HarborRegistryClient, request: Request, entries: list[Dataset | PackageDataset]
) -> dict[tuple[str, str], frozenset[str]]:
    """Per (name, version), the tasks this deployment cannot run for want of a declared image,
    when it cannot build task images (`Settings.task_image_build_configured`). Registry and custom
    entries read only the DB copy, so the list makes no GitHub call; a task the sync has not stored
    yet is not counted until it is stored, while a task on neither GitHub nor Hugging Face or of a
    version whose image cannot be pulled is counted at once (`tasks_without_image`), as is a known
    Compose task on a deployment that does not run them (`Settings.runs_compose_tasks`). With a
    builder only those last tasks are counted (`tasks_never_run`)."""
    datasets = [entry for entry in entries if isinstance(entry, Dataset)]
    settings = get_settings()
    if settings.task_image_build_configured:
        return tasks_never_run(datasets, runs_compose=settings.runs_compose_tasks)
    packages = [
        (entry.name, entry.version) for entry in entries if isinstance(entry, PackageDataset)
    ]
    async with request.app.state.session_factory() as session:
        stored = await tasks_without_image(
            session,
            registry,
            datasets,
            request.app.state.task_toml_sync.heads,
            read_unstored=False,
            runs_compose=settings.runs_compose_tasks,
        )
    # The connection is closed before the package registry is called.
    return stored | await package_tasks_without_image(registry, packages)


def _listed_version(
    source: DatasetSource, latest: Dataset | PackageDataset, profiles: dict[str, DatasetProfile]
) -> str:
    profile = profiles.get(latest.name)
    # Hub and custom repository datasets show the pinned version; registry lists each one.
    pinned = profile.pinned_version if profile and source != "registry" else None
    return pinned or latest.version


async def _publish_defaults_once(request: Request, registry: HarborRegistryClient) -> None:
    """Publish the runnable versions of a new installation, as the list shows them. Waits for a
    list where every source answered, so a source that was down is not left out."""
    async with request.app.state.session_factory() as session:
        if await dataset_profiles.defaults_published(session):
            return
        profiles = await dataset_profiles.list_profiles(session)
    try:
        datasets: list[tuple[DatasetSource, Dataset | PackageDataset]] = [
            *(("registry", dataset) for dataset in await registry.list_datasets()),
            *(("hub", dataset) for dataset in await registry.list_package_datasets()),
            *(("inhouse", dataset) for dataset in await registry.list_repo_datasets()),
        ]
    except (GitHubError, HarborRegistryError) as exc:
        logger.warning("default dataset publication waits for the next list: %s", exc)
        return
    versions = [
        (item.name, _listed_version(source, item, profiles))
        for source, item in datasets
        if _listed_source(source, item.name)
    ]
    if not versions:
        return
    async with request.app.state.session_factory() as session:
        await dataset_profiles.publish_defaults_once(session, versions)
        await session.commit()


async def _pinned(
    registry: HarborRegistryClient, source: DatasetSource, name: str, version: str
) -> Dataset | PackageDataset | None:
    """The entry at the pinned version. If it cannot be read, only that entry is dropped."""
    try:
        if source == "inhouse":
            return await registry.find_repo_dataset(name, version)
        return await registry.package_dataset(name, version)
    except (GitHubError, HarborRegistryError) as exc:
        logger.warning("pinned %s %s left out of the catalog: %s", name, version, exc)
        return None


@router.get("/datasets/best")
async def list_dataset_bests(session: Session, user: CurrentUser) -> list[DatasetBest]:
    """The best per version, for the list cards. Non-admins get published versions only."""
    return await dataset_profiles.best_runs(
        session, published_only=not is_dataset_admin(user), viewer=user
    )


@router.patch("/datasets/{name:path}/profile")
async def update_dataset_profile(
    name: Annotated[str, Path(min_length=1, max_length=200)],
    payload: DatasetProfileUpdate,
    session: Session,
    _user: DatasetAdmin,
) -> DatasetProfileRead:
    """An admin edits a dataset's description. The first edit creates the row."""
    profile = await dataset_profiles.update_profile(session, name, payload)
    return DatasetProfileRead.model_validate(profile)


@router.put("/datasets/{name:path}/{version}/publication")
async def update_dataset_publication(
    name: Annotated[str, Path(min_length=1, max_length=200)],
    version: Annotated[str, Path(min_length=1, max_length=200)],
    payload: DatasetPublicationUpdate,
    session: Session,
    user: DatasetAdmin,
) -> DatasetPublicationRead:
    """An admin publishes or unpublishes one (name, version). Existing task sets and runs stay."""
    return await dataset_profiles.set_published(
        session, name, version, payload.published, by=user.email
    )


@router.put("/datasets/{name:path}/pinned-version")
async def pin_dataset_version(
    name: Annotated[str, Path(min_length=1, max_length=200)],
    payload: DatasetPinUpdate,
    registry: Registry,
    session: Session,
    user: DatasetAdmin,
) -> DatasetProfileRead:
    """Change the version a Hub or custom repository dataset shows. A published dataset moves
    its publication to the new version. Task sets and runs on the old version stay on it."""
    if "/" in name:
        # Tags and revisions move, so a pin on them would mix versions in publication and stats.
        if not payload.version.startswith("sha256:"):
            raise VersionNotFound(VERSION_NOT_FOUND)
        try:
            await registry.package_dataset(name, payload.version)
            head = [item for item in await registry.list_package_datasets() if item.name == name]
        except PackageVersionNotFound as exc:
            raise VersionNotFound(VERSION_NOT_FOUND) from exc
        except HarborRegistryError as exc:
            raise BadGateway(REGISTRY_UNAVAILABLE, code="registry_unavailable") from exc
        # A Hub version can exist for a name the list leaves out.
        if not head:
            raise ValidationFailed(REGISTRY_NOT_PINNABLE, code="registry_not_pinnable")
        [latest] = head
    else:
        try:
            head = [item for item in await registry.list_repo_datasets() if item.name == name]
            found = await registry.find_repo_dataset(name, payload.version)
        except GitHubError as exc:
            raise BadGateway(REGISTRY_UNAVAILABLE, code="registry_unavailable") from exc
        if not head:
            raise ValidationFailed(REGISTRY_NOT_PINNABLE, code="registry_not_pinnable")
        if found is None:
            raise VersionNotFound(VERSION_NOT_FOUND)
        [latest] = head
    profile = await dataset_profiles.list_profiles(session)
    shown = (profile[name].pinned_version if name in profile else None) or latest.version
    pinned = await dataset_profiles.pin_version(
        session, name, payload.version, shown=shown, by=user.email
    )
    return DatasetProfileRead.model_validate(pinned)


@router.post("/datasets/refresh", status_code=204)
async def refresh_datasets(registry: Registry, _user: DatasetAdmin) -> None:
    """The next list rereads upstream registry.json, the Hub, and the custom repository head."""
    registry.refresh()


@router.get("/datasets/task-summaries")
async def list_dataset_task_summaries(
    registry: Registry, request: Request, _user: CurrentUser
) -> list[DatasetTaskSummary]:
    """Task counts by difficulty and category for each published version, so list cards do not
    call tasks per version.

    Counts the same declarations as the tasks lookup. Tasks not stored yet and versions that
    cannot be found are left out.
    """
    async with request.app.state.session_factory() as session:
        publications = await dataset_profiles.list_publications(session)
    summaries = []
    for name, version in sorted(publications):
        try:
            found = await _version(registry, name, version)
        except BadGateway:
            found = None
        if found is None:
            continue
        declarations = await _declarations(registry, request, found, name, version)
        metadata = [(toml or {}).get("metadata") or {} for _task, toml in declarations]
        difficulties = Counter(_text(item.get("difficulty")) for item in metadata)
        categories = Counter(_text(item.get("category")) for item in metadata)
        categories.pop(None, None)
        summaries.append(
            DatasetTaskSummary(
                name=name,
                version=version,
                easy=difficulties["easy"],
                medium=difficulties["medium"],
                hard=difficulties["hard"],
                categories=[
                    CategoryCount(name=category, count=count)
                    for category, count in sorted(categories.items(), key=lambda c: (-c[1], c[0]))
                ],
            )
        )
    return summaries


# Some dataset names contain '/' (scale-ai/swe-atlas-qna). A single segment would leave no way
# to call that entry's tasks. :path takes as much as it can while leaving the fixed tail.
@router.get("/datasets/{name:path}/{version}/tasks")
async def list_dataset_tasks(
    name: str, version: str, registry: Registry, request: Request, _user: CurrentUser
) -> list[DatasetTask]:
    """This version's tasks and their task.toml declarations, for the task picker and table.

    Declarations come from stored task.toml or package task versions, not from GitHub, though
    finding a custom repository version may still read its registry.json. Tasks not stored yet
    return only their name and wake the sync.
    """
    found = await _version(registry, name, version)
    if found is None:
        raise NotFound(DATASET_NOT_FOUND, code="dataset_version_not_found")
    return [
        _dataset_task(task, toml)
        for task, toml in await _declarations(registry, request, found, name, version)
    ]


async def _version(
    registry: HarborRegistryClient, name: str, version: str
) -> Dataset | PackageDataset | None:
    """The entry for (name, version), or None. A custom repository commit other than the head is
    looked up in registry.json at that commit."""
    try:
        found = await registry.find_repo_dataset(name, version)
    except GitHubError as exc:
        raise BadGateway(REGISTRY_UNAVAILABLE, code="registry_unavailable") from exc
    if found is None:
        found = next(
            (
                dataset
                for _source, dataset in await _datasets(registry, in_house=False)
                if dataset.name == name and dataset.version == version
            ),
            None,
        )
    if found is None and "/" in name:
        # A pinned Hub version is not latest, so it is not in the list.
        try:
            found = await registry.package_dataset(name, version)
        except PackageVersionNotFound:
            found = None
        except HarborRegistryError as exc:
            raise BadGateway(REGISTRY_UNAVAILABLE, code="registry_unavailable") from exc
    return found


async def _declarations(
    registry: HarborRegistryClient,
    request: Request,
    found: Dataset | PackageDataset,
    name: str,
    version: str,
) -> list[tuple[str, dict | None]]:
    """Each task name's declaration, shaped like task.toml. None for tasks not readable."""
    if isinstance(found, PackageDataset):
        try:
            tomls = await registry.package_task_tomls(name, version)
        except HarborRegistryError as exc:
            logger.warning("package task declarations left out: %s", exc)
            tomls = {}
        return [(task, tomls.get(task)) for task in found.task_names]
    async with request.app.state.session_factory() as session:
        stored = await stored_task_tomls(
            session, found.tasks, request.app.state.task_toml_sync.heads
        )
    if any(toml is None for toml in stored):
        request.app.state.task_toml_sync.request(name, version)
    return list(zip(found.task_names, stored, strict=True))


@router.get("/datasets/{name:path}/{version}/task-runs")
async def list_task_runs(
    name: str,
    version: str,
    task: Annotated[str, Query(min_length=1)],
    session: Session,
    user: CurrentUser,
    result: Literal["all", "resolved", "failed"] = "all",
) -> list[TaskRun]:
    """The 5 latest runs of this version that include this task. task is a query since names
    contain '/'. Results are per-trial values stored on the run; no artifacts are read."""
    return await dataset_profiles.task_runs(session, name, version, task, result, viewer=user)


@router.get("/datasets/{name:path}/{version}/stats")
async def show_dataset_stats(
    name: str, version: str, session: Session, user: CurrentUser
) -> DatasetStats:
    """Per-task stats and the About tab summary for runs on this version. No registry lookup."""
    return await dataset_profiles.dataset_stats(session, name, version, user)


def _dataset_task(name: str, toml: dict | None) -> DatasetTask:
    """Copy only the task.toml fields the screen uses. Missing fields are None."""
    if toml is None:
        return DatasetTask(
            name=name, difficulty=None, category=None, network_mode=None, environment=None
        )
    metadata = toml.get("metadata") or {}
    agent = toml.get("agent") or {}
    verifier = toml.get("verifier") or {}
    environment = toml.get("environment") or {}
    artifacts = toml.get("artifacts")
    return DatasetTask(
        name=name,
        difficulty=_text(metadata.get("difficulty")),
        category=_text(metadata.get("category")),
        network_mode=phase_network_mode(agent, environment),
        environment=TaskEnvironment(
            # A separate verifier container uses its own declaration as the base policy
            # (`resolve_trial_network_plan` in harbor 0.25.0 `trial/network_policy.py`).
            verifier_network_mode=phase_network_mode(
                verifier, verifier.get("environment") or environment
            ),
            agent_timeout_sec=agent.get("timeout_sec"),
            verifier_timeout_sec=verifier.get("timeout_sec"),
            build_timeout_sec=environment.get("build_timeout_sec"),
            cpus=environment.get("cpus"),
            memory_mb=environment.get("memory_mb") or _size_mb(environment.get("memory")),
            storage_mb=environment.get("storage_mb") or _size_mb(environment.get("storage")),
            # A verifier environment without a mode means separate (harbor 0.25.0 `VerifierConfig`).
            verifier_environment_mode=verifier.get("environment_mode")
            or ("separate" if verifier.get("environment") else None),
            artifacts=None
            if artifacts is None
            else [item if isinstance(item, str) else item.get("source") for item in artifacts],
        ),
    )


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _size_mb(value: object) -> int | None:
    """Legacy `memory` and `storage` values like "2G" to MB, by the same rule as `_parse_size_to_mb`
    in harbor 0.25.0 `EnvironmentConfig`. None when unreadable."""
    if not isinstance(value, str):
        return None
    size = value.strip().upper()
    scale = {"G": 1024, "M": 1, "K": 1 / 1024}.get(size[-1:])
    try:
        return int(float(size[:-1]) * scale) if scale else None
    except ValueError:
        return None


async def _datasets(
    registry: HarborRegistryClient, *, in_house: bool = True
) -> list[tuple[DatasetSource, Dataset | PackageDataset]]:
    try:
        datasets: list[tuple[DatasetSource, Dataset | PackageDataset]] = [
            ("registry", dataset)
            for dataset in await registry.list_datasets()
            if _listed_source("registry", dataset.name)
        ]
    except HarborRegistryError as exc:
        raise BadGateway(REGISTRY_UNAVAILABLE, code="registry_unavailable") from exc
    # The package registry is a separate source from registry.json. registry.json entries must
    # still show when it is down.
    try:
        datasets += [("hub", dataset) for dataset in await registry.list_package_datasets()]
    except HarborRegistryError as exc:
        logger.warning("package datasets left out of the catalog: %s", exc)
    # The custom repository is also separate; for the same reason the rest shows when it fails.
    # Requests for upstream dataset tasks only do not need it and skip it (`in_house`).
    if not in_house:
        return datasets
    try:
        datasets += [
            ("inhouse", dataset)
            for dataset in await registry.list_repo_datasets()
            if _listed_source("inhouse", dataset.name)
        ]
    except GitHubError as exc:
        logger.warning("in-house datasets left out of the catalog: %s", exc)
    return datasets
