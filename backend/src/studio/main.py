import asyncio
import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from studio import __version__
from studio.api.agents import router as agents_router
from studio.api.api_keys import router as api_keys_router
from studio.api.api_tokens import router as api_tokens_router
from studio.api.auth import enabled_methods
from studio.api.auth import router as auth_router
from studio.api.catalog import router as catalog_router
from studio.api.compare_reports import router as compare_reports_router
from studio.api.experiments import router as experiments_router
from studio.api.inbox import router as inbox_router
from studio.api.insights import router as insights_router
from studio.api.rollouts import router as rollouts_router
from studio.api.run_variants import router as run_variants_router
from studio.api.runs import router as runs_router
from studio.api.task_sets import router as task_sets_router
from studio.api.tasks import router as tasks_router
from studio.api.users import router as users_router
from studio.core.config import DEFAULT_ISSUE_REPORT_URL, EPHEMERAL_ENVS, get_settings
from studio.core.errors import register_error_handlers
from studio.core.logging import RequestIdMiddleware, configure_logging
from studio.core.metrics import MetricsMiddleware, MetricsServer
from studio.database.base import (
    bootstrap,
    build_engine,
    build_session_factory,
    discard_local_database,
)
from studio.models.health import Health
from studio.password_auth import install as install_password_auth
from studio.providers.gcp.span_usage import SpanUsageReader
from studio.providers.github import GitHubClient
from studio.providers.harbor.registry import HarborRegistryClient
from studio.providers.llm.openai_compatible import LlmClient
from studio.providers.llm.openrouter import OpenRouterClient
from studio.providers.package_index import PackageIndexClient
from studio.providers.storage import open_store
from studio.services import bench
from studio.services.install_sample import create_dev_sample
from studio.services.notifications import sweep_forever
from studio.services.rollouts import sync_forks_forever
from studio.services.runs import sync_unfinished_forever
from studio.services.task_tomls import TaskTomlSync

# Where the SPA build lands in the image: the Dockerfile copies frontend/dist here under WORKDIR
# /app. It is absent in local development, so mounting is skipped.
DEFAULT_STATIC_DIR = Path("static")

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.log_level)
    if settings.env not in EPHEMERAL_ENVS and not enabled_methods(app, settings):
        raise RuntimeError(
            "No sign-in method is turned on. Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET, "
            "or the GITHUB_APP_* values, or remove PASSWORD_AUTH_ENABLED=false."
        )
    engine = build_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
    )
    app.state.engine = engine
    app.state.session_factory = build_session_factory(engine)
    # One shared client, like the engine; one per request would redo the TLS handshake on every
    # external call.
    github = GitHubClient(token=settings.github_token)
    app.state.github = github
    package_index = PackageIndexClient()
    app.state.package_index = package_index
    llm = LlmClient()
    app.state.llm = llm
    openrouter = OpenRouterClient()
    app.state.openrouter = openrouter
    # This one holds the downloaded registry, so it especially must be shared; one per request
    # would download it every time.
    harbor_registry = HarborRegistryClient(
        github=github, repo_datasets_repo=settings.repo_datasets_repo
    )
    app.state.harbor_registry = harbor_registry
    # Fills the DB copy of task.toml read by the Datasets screen and submission checks. Opening a
    # version not stored yet wakes it, so it exists even where the periodic task is not started.
    task_toml_sync = TaskTomlSync(app.state.session_factory, harbor_registry, settings.github_token)
    app.state.task_toml_sync = task_toml_sync
    # Credentials load on the first GCS call, so the app boots locally without ADC.
    gcs = open_store(settings.harbor_results_uri, settings.results_bucket)
    app.state.gcs = gcs
    # Results and spans pick their store separately: a deployment may keep one local.
    trace_gcs = (
        None
        if not settings.agent_trace_source_uri
        else open_store(settings.agent_trace_uri, settings.agent_trace_bucket)
    )
    app.state.trace_gcs = trace_gcs
    app.state.trace_source_uri = settings.agent_trace_source_uri
    if trace_gcs is None or not settings.agent_trace_source_uri:
        logger.error("trace screen and bundle are not configured: AGENT_TRACE_URI is not set")
    # Token and cost totals read the same bucket and prefix, sharing the client above. The reader is
    # separate because it remembers objects already read.
    trace_usage = (
        None
        if trace_gcs is None or not settings.agent_trace_source_uri
        else SpanUsageReader(trace_gcs, settings.agent_trace_source_uri)
    )
    app.state.trace_usage = trace_usage
    # Periodic task recovering the status of unfinished runs, so finished runs nobody opened stop
    # holding concurrent trial slots (run_capacity in services/runs.py).
    app.state.status_sync = None
    # Periodic task copying fork runs' status and results to their rollouts. It judges completion
    # from the status the task above sets (sync_forks_once in services/rollouts.py).
    app.state.fork_sync = None
    # Periodic task scanning runs and recording inbox entries. It reads row status, not changing it.
    app.state.notifier = None
    # Periodic task filling the task.toml copy. Without a token it cannot read private repositories
    # and is limited to 60 requests an hour, so it is not started.
    app.state.task_toml_loop = None
    # Metrics are served here, not on the app port, which the external load balancer exposes without
    # authentication.
    metrics_server = (
        MetricsServer(app.state, settings.metrics_port)
        if settings.metrics_port is not None
        else None
    )
    app.state.metrics_server = metrics_server
    try:
        # Only a volatile DB gets its schema here. Postgres does not even get a connection.
        await bootstrap(engine)
        # Modules run their startup work here, after the tables exist.
        for hook in app.state.startup_hooks:
            await hook(app)
        # A volatile DB gets the sample after the hooks, so a first admin one of them creates owns
        # it instead.
        if engine.dialect.name == "sqlite":
            async with app.state.session_factory() as session:
                await create_dev_sample(session)
                await session.commit()
        # After bootstrap, like the inbox task; started earlier, the first scrape would hit tables
        # that do not exist yet.
        if metrics_server is not None:
            await metrics_server.start()
        # After bootstrap, like the metrics server. Skipped when runs cannot be submitted, which
        # also keeps unit tests on a machine with a kubeconfig from calling a real cluster.
        if bench.is_configured():
            app.state.status_sync = asyncio.create_task(
                sync_unfinished_forever(
                    app.state.session_factory, gcs=gcs, usage_reader=trace_usage
                )
            )
            app.state.fork_sync = asyncio.create_task(
                sync_forks_forever(app.state.session_factory, gcs=gcs)
            )
        if settings.github_token:
            app.state.task_toml_loop = asyncio.create_task(task_toml_sync.forever())
        app.state.notifier = asyncio.create_task(
            sweep_forever(
                app.state.session_factory,
                gcs=gcs,
                usage_reader=trace_usage,
            )
        )
        yield
    finally:
        if metrics_server is not None:
            await metrics_server.stop()
        # Only cancelling would leave sleeping tasks behind and the loop would not close.
        for task in (
            app.state.notifier,
            app.state.status_sync,
            app.state.fork_sync,
            app.state.task_toml_loop,
        ):
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        await llm.aclose()
        await openrouter.aclose()
        await harbor_registry.aclose()
        await gcs.aclose()
        if trace_gcs is not None:
            await trace_gcs.aclose()
        await github.aclose()
        await package_index.aclose()
        await engine.dispose()
        discard_local_database(engine)


def create_app(static_dir: Path | None = None) -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="agent-studio", version=__version__, lifespan=lifespan)
    app.add_middleware(RequestIdMiddleware)
    app.add_middleware(MetricsMiddleware)
    # Without SESSION_SECRET a new one is made per process (a restart signs everyone out), so the
    # app starts locally without OAuth settings. Deployed environments require the value.
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.session_secret or secrets.token_urlsafe(32),
        same_site="lax",
        https_only=settings.env not in ("local", "demo"),
        max_age=settings.session_max_age,
    )
    register_error_handlers(app)
    app.state.sign_in_methods = []
    app.state.signup_methods = []
    app.state.startup_hooks = []
    install_password_auth(app)
    app.include_router(auth_router)
    app.include_router(runs_router)
    app.include_router(run_variants_router)

    @app.get("/healthz", response_model_exclude_none=True)
    def healthz() -> Health:
        """Service status. The DB is not checked."""
        settings = get_settings()
        # Public builds set the commit hash as COMMIT_SHA, so every env reports the package version
        # as version and the build commit as commit.
        # Only the default form is known to take a version. It has a Version field (`id: version`
        # in .github/ISSUE_TEMPLATE/bug_report.yml), and GitHub fills an issue form's text fields
        # from URL query parameters:
        # https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/creating-an-issue#creating-an-issue-from-a-url-query
        issue_report_url = settings.issue_report_url
        if issue_report_url == DEFAULT_ISSUE_REPORT_URL:
            issue_report_url += f"&version={quote(__version__)}"
        return Health(
            status="ok",
            version=__version__,
            env=settings.env,
            commit=settings.commit_sha,
            issue_report_url=issue_report_url,
        )

    # Register API routers here, before the SPA fallback.
    app.include_router(agents_router)
    app.include_router(api_keys_router)
    app.include_router(api_tokens_router)
    app.include_router(catalog_router)
    app.include_router(compare_reports_router)
    app.include_router(insights_router)
    app.include_router(inbox_router)
    app.include_router(rollouts_router, prefix="/api/rollouts")
    app.include_router(tasks_router)
    app.include_router(task_sets_router)
    app.include_router(experiments_router)
    app.include_router(users_router)

    _mount_spa(app, DEFAULT_STATIC_DIR if static_dir is None else static_dir)
    return app


def _mount_spa(app: FastAPI, static_dir: Path) -> None:
    """Serve the SPA as the fallback.

    It is a catch-all, so it must be registered last. /healthz, /docs, /openapi.json and the API
    routers registered earlier match before it.
    """
    index = static_dir / "index.html"
    if not index.is_file():
        return

    root = static_dir.resolve()
    index_path = index.resolve()
    assets = static_dir / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    @app.get("/{spa_path:path}", include_in_schema=False)
    def spa(spa_path: str) -> FileResponse:
        # An undefined API path must be a 404, not index.html; otherwise the frontend gets HTML
        # instead of JSON and fails to parse it.
        if spa_path.startswith("api/"):
            raise HTTPException(status_code=404)

        if spa_path:
            candidate = (root / spa_path).resolve()
            # Keep ../ from reading outside static.
            if candidate.is_file() and candidate.is_relative_to(root) and candidate != index_path:
                return FileResponse(candidate)
        # A cached old index.html would load assets a deploy removed and show a blank screen.
        return FileResponse(index, headers={"Cache-Control": "no-cache"})


app = create_app()
