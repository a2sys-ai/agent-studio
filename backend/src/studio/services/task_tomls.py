"""DB copy of task.toml files on GitHub and Hugging Face. Screens and submission checks read the
DB; only the sync reads the repositories, Hugging Face without a token.

Reading the contents API per task would exhaust the server token's hourly limit. Content at a
(repo, commit, path) never changes, so stored files are never re-read; the sync resolves `HEAD` to
a commit and reads only the tasks missing from the DB.
"""

import asyncio
import logging
import time
import tomllib
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from itertools import batched

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from studio.database.tables import TaskToml
from studio.providers.github import (
    GitHubError,
    read_commit_files,
    read_git_files,
    resolve_head,
)
from studio.providers.harbor.registry import (
    GITHUB_PREFIX,
    HUGGING_FACE_PREFIX,
    Dataset,
    HarborRegistryClient,
    HarborRegistryError,
    Task,
    github_repo,
    phase_network_mode,
)
from studio.services import datasets as dataset_profiles

logger = logging.getLogger(__name__)

# Sync interval. Opening an unstored version on the screen runs a cycle right away
# (`TaskTomlSync.request`).
SYNC_SECONDS = 600
# Minimum gap between screen-triggered cycles, so a version whose tasks never store does not start
# one per view. Requests in between are stored together in the next cycle.
REQUEST_SECONDS = 60
# Values per IN clause.
IN_CHUNK = 500
TASK_TOML = "task.toml"
# Tasks not stored yet that `tasks_without_image` reads from GitHub in one call. One REST read
# each, so a submission of a large unstored version spends at most this much of the hourly quota;
# the rest are not judged.
UNSTORED_READS = 20
# What registry.json writes in place of a commit. harbor resolves it to the default branch head
# when downloading.
HEAD = "HEAD"
# registry.json versions whose declared images cannot be pulled, so no deployment can run them: a
# builder only builds tasks that declare no image. ds-1000 declares `ds1000:latest`, a local tag
# Docker Hub does not have.
IMAGE_NOT_PULLABLE = frozenset({("ds-1000", "head")})
# featurebench tasks that ship `environment/docker-compose.yaml`. The lite and modal versions take
# their tasks from the same folders.
_FEATUREBENCH_COMPOSE = frozenset(
    {
        "huggingface__accelerate.a73fd3a1.test_big_modeling.a10a845e.lv1",
        "huggingface__transformers.e2e8dbed.test_candidate_generator.bc0ea399.lv1",
        "huggingface__transformers.e2e8dbed.test_chat_template_utils.8c88f8ec.lv1",
        "huggingface__transformers.e2e8dbed.test_feature_extraction_auto.13dd67ea.lv1",
        "huggingface__transformers.e2e8dbed.test_modeling_colpali.370cfbdd.lv1",
        "huggingface__transformers.e2e8dbed.test_modeling_informer.de781186.lv1",
        "huggingface__transformers.e2e8dbed.test_modeling_lightglue.3d3d57cb.lv1",
        "huggingface__transformers.e2e8dbed.test_modeling_mimi.3118abde.lv1",
        "huggingface__transformers.e2e8dbed.test_modeling_pixtral.a620bb0b.lv1",
        "huggingface__transformers.e2e8dbed.test_modeling_pixtral.a620bb0b.lv2",
        "huggingface__transformers.e2e8dbed.test_modeling_prompt_depth_anything.2d54afdc.lv1",
        "huggingface__transformers.e2e8dbed.test_modeling_seggpt.f9e83f60.lv1",
        "huggingface__transformers.e2e8dbed.test_modeling_seggpt.f9e83f60.lv2",
        "huggingface__transformers.e2e8dbed.test_modeling_speech_encoder_decoder.b0d78d76.lv1",
        "huggingface__transformers.e2e8dbed.test_modeling_speech_to_text.e53c8eb4.lv1",
        "huggingface__transformers.e2e8dbed.test_modeling_speech_to_text.e53c8eb4.lv2",
        "huggingface__transformers.e2e8dbed.test_modeling_swin2sr.f5cba486.lv1",
        "huggingface__transformers.e2e8dbed.test_modeling_swin2sr.f5cba486.lv2",
        "huggingface__transformers.e2e8dbed.test_modeling_time_series_transformer.b0ef2ff5.lv1",
        "huggingface__transformers.e2e8dbed.test_modeling_vitmatte.2d342386.lv1",
        "huggingface__transformers.e2e8dbed.test_modeling_vitpose.30ffd86e.lv1",
        "huggingface__transformers.e2e8dbed.test_modeling_vitpose.30ffd86e.lv2",
        "huggingface__transformers.e2e8dbed.test_modeling_vits.6379a2ba.lv2",
        "huggingface__transformers.e2e8dbed.test_modeling_zoedepth.e19636d3.lv1",
        "huggingface__transformers.e2e8dbed.test_processing_git.7342da79.lv1",
        "huggingface__transformers.e2e8dbed.test_processing_grounding_dino.3d24a7e6.lv1",
        "huggingface__transformers.e2e8dbed.test_processing_owlvit.56ec5dc9.lv1",
        "huggingface__transformers.e2e8dbed.test_processing_samhq.7732c356.lv1",
        "huggingface__transformers.e2e8dbed.test_processing_wav2vec2.4f660c78.lv1",
        "huggingface__transformers.e2e8dbed.test_processor_auto.d9626018.lv1",
        "huggingface__transformers.e2e8dbed.test_serve.4e7860c7.lv1",
        "huggingface__transformers.e2e8dbed.test_tests_fetcher.e1abe0dd.lv1",
        "huggingface__transformers.e2e8dbed.test_tokenization_gpt_sw3.18420a43.lv1",
        "huggingface__transformers.e2e8dbed.test_tokenization_prophetnet.ca02e775.lv1",
        "huggingface__transformers.e2e8dbed.test_video_processing_auto.c41f8df4.lv1",
        "huggingface__trl.02a34777.test_data_utils.827a9d15.lv1",
        "huggingface__trl.02a34777.test_data_utils.827a9d15.lv2",
        "linkedin__liger-kernel.c856fbab.test_fused_add_rms_norm.fecadbdf.lv1",
        "linkedin__liger-kernel.c856fbab.test_fused_linear_jsd.4bd46945.lv1",
        "linkedin__liger-kernel.c856fbab.test_fused_neighborhood_attention.78217be4.lv2",
        "linkedin__liger-kernel.c856fbab.test_layer_norm.ed322799.lv1",
        "linkedin__liger-kernel.c856fbab.test_mini_models.96209d55.lv1",
        "linkedin__liger-kernel.c856fbab.test_multi_token_attention.4c06a35b.lv1",
        "linkedin__liger-kernel.c856fbab.test_poly_norm.7b0e3399.lv1",
    }
)
# registry.json versions whose tasks start from `environment/docker-compose.yaml` and declare no
# image, mapped to those tasks, or to None when every task does. Only a deployment that runs such
# tasks (`Settings.runs_compose_tasks`) can run them: the `kubernetes` environment refuses them
# before any pod exists (`KubernetesEnvironment.start` in
# `harbor/agents/kubernetes_environment.py`). harbor looks for that file name only, so a task whose
# `docker-compose.yml` is part of the task (termigen-environments) runs as usual.
COMPOSE_WITHOUT_IMAGE: Mapping[tuple[str, str], frozenset[str] | None] = {
    ("cooperbench", "1.0"): None,
    ("featurebench", "1.0"): _FEATUREBENCH_COMPOSE,
    ("featurebench-lite", "1.0"): _FEATUREBENCH_COMPOSE,
    ("featurebench-lite-modal", "1.0"): _FEATUREBENCH_COMPOSE,
    ("featurebench-modal", "1.0"): _FEATUREBENCH_COMPOSE,
    ("kumo", "1.0"): None,
    ("kumo", "easy"): None,
    ("kumo", "hard"): None,
    ("kumo", "parity"): None,
    ("ml-dev-bench", "1.0"): None,
    ("seta-env", "1.0"): frozenset({"1133", "1198", "890", "892", "973"}),
    ("swe-lancer-diamond", "all"): None,
    ("swe-lancer-diamond", "ic"): None,
    ("swe-lancer-diamond", "manager"): None,
}

TaskKey = tuple[str, str, str]


def task_key(task: Task, heads: Mapping[str, str]) -> TaskKey | None:
    """Key for finding the DB row: repo, commit and task folder path. The repo is `owner/name` on
    GitHub and the git URL on Hugging Face (`github_repo` leaves it as is). For a `HEAD` task the
    commit is the repo head the sync last resolved (`TaskTomlSync.heads`), or None if not resolved
    yet."""
    repo = github_repo(task.git_url)
    commit = heads.get(repo) if task.git_commit_id == HEAD else task.git_commit_id
    return None if commit is None else (repo, commit, task.path)


async def stored_task_tomls(
    session: AsyncSession, tasks: Sequence[Task], heads: Mapping[str, str]
) -> list[dict | None]:
    """The stored task.toml per task. None for tasks not stored yet or whose file is not TOML."""
    keys = [task_key(task, heads) for task in tasks]
    contents = await _stored(session, [key for key in keys if key is not None])
    return [_parsed(contents.get(key), task) for key, task in zip(keys, tasks, strict=True)]


async def network_restricted_in_house(
    session: AsyncSession,
    registry: HarborRegistryClient,
    name: str,
    sha: str,
    task_names: list[str],
) -> frozenset[str]:
    """Tasks chosen from one custom dataset version whose agent step network is not public.

    `registry.json` declares no network, so this reads the task.toml at that commit, fetching
    unstored tasks rather than assuming them public. Tasks whose version or name cannot be found
    are left out.
    """
    entry = await registry.find_repo_dataset(name, sha)
    if entry is None:
        return frozenset()
    wanted = set(task_names)
    chosen = [task for task in entry.tasks if task.name in wanted]
    # Custom version tasks carry a commit sha, so there is no `HEAD`.
    tomls = await stored_task_tomls(session, chosen, {})
    missing = [task for task, toml in zip(chosen, tomls, strict=True) if toml is None]
    read = iter(await registry.read_task_tomls(missing))
    filled = [toml if toml is not None else next(read) for toml in tomls]
    return frozenset(
        task.name
        for task, toml in zip(chosen, filled, strict=True)
        if phase_network_mode(toml.get("agent"), toml.get("environment")) != "public"
    )


def declares_image(toml: Mapping[str, object]) -> bool:
    """Whether a task declaration names a prebuilt image (`[environment] docker_image`)."""
    environment = toml.get("environment")
    return isinstance(environment, dict) and bool(environment.get("docker_image"))


async def tasks_without_image(
    session: AsyncSession,
    registry: HarborRegistryClient,
    datasets: Sequence[Dataset],
    heads: Mapping[str, str],
    *,
    read_unstored: bool,
    runs_compose: bool,
) -> dict[tuple[str, str], frozenset[str]]:
    """Per (name, version) of the registry.json and custom entries, the tasks read that declare no
    prebuilt image, plus the tasks this deployment cannot run whatever they declare
    (`tasks_never_run`). `runs_compose` is `Settings.runs_compose_tasks`. Entries with none are
    left out.

    Without a builder (`Settings.task_image_build_configured`) such a task cannot run: a
    `kubernetes` deployment without one runs only a declared image (`KubernetesEnvironment.start` in
    `harbor/agents/kubernetes_environment.py`). Every task is read from the DB copy; with
    `read_unstored` up to `UNSTORED_READS` tasks not stored yet are read from GitHub, which the
    registry client keeps per ref, so that caller first moves `HEAD` tasks to a commit
    (`_heads_pinned` in `runs.py`). A GitHub task whose declaration is not read yet is in no set,
    so nothing is claimed about it until the sync stores it.
    """
    tasks = [(dataset, task) for dataset in datasets for task in dataset.tasks]
    tomls = await stored_task_tomls(session, [task for _dataset, task in tasks], heads)
    if read_unstored:
        # `read_task_tomls` reads through the GitHub API, so Hugging Face tasks wait for the sync.
        unstored = [
            index
            for index, toml in enumerate(tomls)
            if toml is None
            and not _never_runs(*tasks[index], runs_compose=runs_compose)
            and tasks[index][1].git_url.startswith(GITHUB_PREFIX)
        ][:UNSTORED_READS]
        read = await asyncio.gather(*(_read_task_toml(registry, tasks[i][1]) for i in unstored))
        for index, toml in zip(unstored, read, strict=True):
            tomls[index] = toml
    without: defaultdict[tuple[str, str], set[str]] = defaultdict(set)
    for (dataset, task), toml in zip(tasks, tomls, strict=True):
        if _never_runs(dataset, task, runs_compose=runs_compose) or (
            toml is not None and not declares_image(toml)
        ):
            without[(dataset.name, dataset.version)].add(task.name)
    return {key: frozenset(names) for key, names in without.items()}


def tasks_never_run(
    datasets: Sequence[Dataset], *, runs_compose: bool
) -> dict[tuple[str, str], frozenset[str]]:
    """Per (name, version), the tasks treated as unable to run on this deployment, builder or not
    (`_never_runs`). `runs_compose` is `Settings.runs_compose_tasks`. Reads nothing. Entries with
    none are left out."""
    without: defaultdict[tuple[str, str], set[str]] = defaultdict(set)
    for dataset in datasets:
        for task in dataset.tasks:
            if _never_runs(dataset, task, runs_compose=runs_compose):
                without[(dataset.name, dataset.version)].add(task.name)
    return {key: frozenset(names) for key, names in without.items()}


def _never_runs(dataset: Dataset, task: Task, *, runs_compose: bool) -> bool:
    """Whether a task is treated as unable to run, decided without its declaration: its version's
    declared image cannot be pulled (`IMAGE_NOT_PULLABLE`), the sync (`TaskTomlSync.once`) never
    reads its declaration (`_readable`), so the product cannot tell what the task needs, unlike a
    task the sync has not stored yet, or it starts from Compose without an image on a deployment
    that does not run such tasks (`COMPOSE_WITHOUT_IMAGE`)."""
    key = (dataset.name, dataset.version)
    return (
        key in IMAGE_NOT_PULLABLE
        or not _readable(task)
        or (not runs_compose and _compose_without_image(key, task.name))
    )


def _compose_without_image(key: tuple[str, str], task_name: str) -> bool:
    if key not in COMPOSE_WITHOUT_IMAGE:
        return False
    names = COMPOSE_WITHOUT_IMAGE[key]
    return names is None or task_name in names


def _readable(task: Task) -> bool:
    """Whether the sync reads the task's declaration: on GitHub, or on Hugging Face at a commit.
    Only GitHub heads are resolved; every Hugging Face task in registry.json carries a commit."""
    if task.git_url.startswith(GITHUB_PREFIX):
        return True
    return task.git_url.startswith(HUGGING_FACE_PREFIX) and task.git_commit_id != HEAD


async def package_tasks_without_image(
    registry: HarborRegistryClient,
    packages: Sequence[tuple[str, str]],
    *,
    among: Collection[str] | None = None,
) -> dict[tuple[str, str], frozenset[str]]:
    """Per (name, version) of the package versions, the tasks (`org/name`) that declare no prebuilt
    image, by the rule of `tasks_without_image`. `among` narrows the tasks to those names. A
    version the registry does not answer for is left out. The registry client keeps a digest's
    declarations for the process."""

    async def without(name: str, version: str) -> frozenset[str]:
        try:
            tomls = await registry.package_task_tomls(name, version)
        except HarborRegistryError as exc:
            logger.warning("image declarations of %s %s left unread: %s", name, version, exc)
            return frozenset()
        return frozenset(
            task
            for task, toml in tomls.items()
            if (among is None or task in among) and not declares_image(toml)
        )

    read = await asyncio.gather(*(without(name, version) for name, version in packages))
    return {package: names for package, names in zip(packages, read, strict=True) if names}


async def _read_task_toml(registry: HarborRegistryClient, task: Task) -> dict | None:
    try:
        [toml] = await registry.read_task_tomls([task])
    except (GitHubError, HarborRegistryError) as exc:
        logger.warning("task.toml of %s left unread: %s", task.name, exc)
        return None
    return toml


class TaskTomlSync:
    """Periodic task storing task.toml files of the versions to show: custom repository heads,
    published and pinned versions, and unstored versions the screen opened.

    Each (repo, commit) is fetched once with git, so no REST quota is used. When two pods insert the
    same rows, the later one drops its batch and loses nothing.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        registry: HarborRegistryClient,
        token: str | None,
    ) -> None:
        self._session_factory = session_factory
        self._registry = registry
        self._token = token
        self._requested: set[tuple[str, str]] = set()
        self._wake = asyncio.Event()
        self._heads: dict[str, str] = {}
        # (repo, commit, path) already fetched. Content never changes, so tasks that produced no row
        # (no task.toml, a symlink, or not UTF-8) are not fetched again every cycle.
        self._read: set[TaskKey] = set()
        self._last_cycle = -float(REQUEST_SECONDS)

    @property
    def heads(self) -> Mapping[str, str]:
        """Head commit last resolved per repo, used by the screen to find rows of `HEAD` tasks."""
        return self._heads

    def request(self, name: str, version: str) -> None:
        """Store this version in the next cycle and wake the cycle now. Called when the screen opens
        an unstored version."""
        self._requested.add((name, version))
        self._wake.set()

    async def forever(self) -> None:
        """Loop that survives a failed cycle, like `sync_unfinished_forever` in services/runs.py."""
        while True:
            self._wake.clear()
            try:
                await self.once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("task.toml sync failed")
            try:
                await asyncio.wait_for(self._wake.wait(), SYNC_SECONDS)
            except TimeoutError:
                continue
            await asyncio.sleep(self._last_cycle + REQUEST_SECONDS - time.monotonic())

    async def once(self) -> None:
        """One cycle. Failing to fetch one (repo, commit) still stores the rest."""
        self._last_cycle = time.monotonic()
        requested = set(self._requested)
        readable = [
            task
            for dataset in await self._wanted(requested)
            for task in dataset.tasks
            if _readable(task)
        ]
        for repo in sorted({github_repo(t.git_url) for t in readable if t.git_commit_id == HEAD}):
            try:
                self._heads[repo] = await resolve_head(repo, self._token)
            except GitHubError as exc:
                # Keep the previously resolved head, if any.
                logger.warning("HEAD of %s left unresolved in this sync: %s", repo, exc)
        tasks = {key for task in readable if (key := task_key(task, self._heads)) is not None}
        async with self._session_factory() as session:
            stored = await _stored(session, tasks)
        missing: dict[tuple[str, str], list[str]] = defaultdict(list)
        for repo, commit, path in sorted(tasks - stored.keys() - self._read):
            missing[(repo, commit)].append(path)
        for (repo, commit), paths in missing.items():
            try:
                await self._fill(repo, commit, paths)
            except GitHubError as exc:
                logger.warning("task.toml of %s@%s left out of this sync: %s", repo, commit, exc)
        self._requested -= requested

    async def _wanted(self, requested: set[tuple[str, str]]) -> list[Dataset]:
        """Versions to store this cycle. Failing to resolve one still stores the rest."""
        wanted: list[Dataset] = []
        try:
            wanted += await self._registry.list_repo_datasets()
        except GitHubError as exc:
            logger.warning("in-house datasets left out of the task.toml sync: %s", exc)
        async with self._session_factory() as session:
            versions = set(await dataset_profiles.list_publications(session))
            versions |= {
                (name, profile.pinned_version)
                for name, profile in (await dataset_profiles.list_profiles(session)).items()
                if profile.pinned_version
            }
        for name, version in sorted(versions | requested):
            if (found := await self._dataset(name, version)) is not None:
                wanted.append(found)
        return wanted

    async def _dataset(self, name: str, version: str) -> Dataset | None:
        """A custom version (commit sha) or a registry.json version. None for Hub versions, which
        are not on GitHub."""
        try:
            found = await self._registry.find_repo_dataset(name, version)
            if found is None:
                found = next(
                    (
                        dataset
                        for dataset in await self._registry.list_datasets()
                        if dataset.name == name and dataset.version == version
                    ),
                    None,
                )
        except (GitHubError, HarborRegistryError) as exc:
            logger.warning("%s %s left out of the task.toml sync: %s", name, version, exc)
            return None
        return found

    async def _fill(self, repo: str, commit: str, paths: list[str]) -> None:
        """Store one commit's tasks, skipping tasks whose task.toml is missing, a symlink or not
        UTF-8. `repo` is a `task_key` repo.

        Patterns cover parent folders, since non-cone matching costs files times patterns. Tasks at
        the repository root list only their own folder.
        """
        patterns = sorted(
            {
                f"/{parent}/*/{TASK_TOML}" if parent else f"/{path}/{TASK_TOML}"
                for path in paths
                for parent in [path.rpartition("/")[0]]
            }
        )
        # Hugging Face datasets are public and read without a token.
        files = (
            await read_git_files(repo, commit, patterns, None)
            if repo.startswith(HUGGING_FACE_PREFIX)
            else await read_commit_files(repo, commit, patterns, self._token)
        )
        rows: list[TaskToml] = []
        for path in paths:
            if (body := files.get(f"{path}/{TASK_TOML}")) is None:
                continue
            try:
                content = body.decode()
            except UnicodeDecodeError as exc:
                # TOML is UTF-8. Skip only this task and store the rest of the commit.
                logger.warning("%s@%s %s/task.toml is not UTF-8: %s", repo, commit, path, exc)
                continue
            rows.append(TaskToml(repo=repo, commit_sha=commit, path=path, content=content))
        if await self._save(rows):
            self._read |= {(repo, commit, path) for path in paths}

    async def _save(self, rows: list[TaskToml]) -> bool:
        """True when stored or nothing to store; False when dropped after another pod's insert."""
        if not rows:
            return True
        async with self._session_factory() as session:
            session.add_all(rows)
            try:
                await session.commit()
            except IntegrityError:
                # Another pod inserted the same rows first. The next cycle stores what is left.
                await session.rollback()
                return False
        return True


async def _stored(session: AsyncSession, keys: Iterable[TaskKey]) -> dict[TaskKey, str]:
    by_commit: dict[tuple[str, str], list[str]] = defaultdict(list)
    for repo, commit, path in set(keys):
        by_commit[(repo, commit)].append(path)
    found: dict[TaskKey, str] = {}
    for (repo, commit), paths in by_commit.items():
        for chunk in batched(paths, IN_CHUNK):
            rows = await session.execute(
                select(TaskToml.path, TaskToml.content).where(
                    TaskToml.repo == repo,
                    TaskToml.commit_sha == commit,
                    TaskToml.path.in_(chunk),
                )
            )
            found.update({(repo, commit, path): content for path, content in rows})
    return found


def _parsed(content: str | None, task: Task) -> dict | None:
    if content is None:
        return None
    try:
        return tomllib.loads(content)
    except tomllib.TOMLDecodeError as exc:
        logger.warning("%s/task.toml is not TOML: %s", task.path, exc)
        return None
