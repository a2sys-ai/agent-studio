"""Real application, migrations and Postgres; only external boundaries are replaced."""

import asyncio
import base64
import json
import os
import secrets
from pathlib import Path

import httpx
import httpx2
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import create_async_engine

from alembic_commands import alembic
from studio.core.config import Settings, get_settings
from studio.database.base import build_engine

from .helpers import ADMIN, MEMBER


@pytest.fixture(autouse=True)
def no_external_http(monkeypatch):
    def refuse(*args, **kwargs):
        raise RuntimeError("Scenario attempted real HTTP; supply a fake external boundary")

    async def refuse_async(*args, **kwargs):
        refuse()

    for library in (httpx, httpx2):
        monkeypatch.setattr(library.HTTPTransport, "handle_request", refuse)
        monkeypatch.setattr(library.AsyncHTTPTransport, "handle_async_request", refuse_async)


async def _server(url, statement):
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            result = await conn.execute(text(statement))
            return result.scalar() if result.returns_rows else None
    finally:
        await engine.dispose()


@pytest.fixture(scope="session")
def scenario_database_url():
    """A database created for this session, so TEST_DATABASE_URL's own tables are never touched."""
    server = os.environ.get("TEST_DATABASE_URL")
    if not server or not server.startswith("postgresql+asyncpg://"):
        raise RuntimeError("Set TEST_DATABASE_URL to a Postgres server that allows CREATE DATABASE")
    name = f"studio_scenario_{secrets.token_hex(6)}"
    # A `database` query parameter would override the path and reach the server's own database.
    url = make_url(server).difference_update_query(["database"]).set(database=name)
    url = url.render_as_string(hide_password=False)
    asyncio.run(_server(server, f'CREATE DATABASE "{name}"'))
    try:
        connected = asyncio.run(_server(url, "SELECT current_database()"))
        if connected != name:
            raise RuntimeError(f"Scenario URL reached {connected!r} instead of {name!r}")
        yield url
    finally:
        asyncio.run(_server(server, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture
def scenario_env(monkeypatch, scenario_database_url):
    url = scenario_database_url
    # Clear developer credentials and execution settings before creating the app.
    for field in Settings.model_fields:
        monkeypatch.delenv(field.upper(), raising=False)
    values = {
        "ENV": "local",
        "DATABASE_URL": url,
        "SESSION_SECRET": secrets.token_urlsafe(32),
        "ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "PUBLIC_BASE_URL": "http://testserver",
        "GOOGLE_CLIENT_ID": "scenario-client",
        "GOOGLE_CLIENT_SECRET": "scenario-secret",
        "ALLOWED_EMAIL_DOMAIN": "example.com",
        "RESULTS_BUCKET": "scenario-results",
        "AGENT_TRACE_URI": "gs://scenario-traces/spans",
        "GITHUB_TOKEN": "",
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    yield values
    get_settings.cache_clear()


@pytest.fixture
async def scenario_database(scenario_env):
    url = scenario_env["DATABASE_URL"]
    await alembic(url, "upgrade", "head")
    engine = build_engine(url)
    try:
        async with engine.begin() as conn:
            names = list(
                await conn.scalars(
                    text(
                        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
                        "AND tablename <> 'alembic_version'"
                    )
                )
            )
            if names:
                quoted = ", ".join('"' + name.replace('"', '""') + '"' for name in names)
                await conn.execute(text(f"TRUNCATE {quoted} RESTART IDENTITY CASCADE"))
    finally:
        await engine.dispose()


@pytest.fixture
def scenario_client(scenario_database, scenario_env):
    # Import after settings are isolated; exercise the real lifespan and router registration.
    from studio.main import create_app

    with TestClient(create_app(static_dir=Path("__no_scenario_static__"))) as client:

        async def accounts():
            from studio.database.tables import Role, User

            async with client.app.state.session_factory() as session:
                session.add_all(
                    [
                        User(email=ADMIN, name="Scenario Admin", role=Role.ADMIN),
                        User(email=MEMBER, name="Scenario Member", role=Role.MEMBER),
                    ]
                )
                await session.commit()

        client.portal.call(accounts)
        # Other Epics own their auth setup, so importing a feature does not depend on auth routes.
        payload = {
            "user": {
                "email": ADMIN,
                "name": "Scenario Admin",
                "picture_url": None,
                "role": "admin",
                "signed_in_with": "github",
            }
        }
        data = base64.b64encode(json.dumps(payload).encode())
        cookie = TimestampSigner(scenario_env["SESSION_SECRET"]).sign(data).decode()
        client.cookies.set("session", cookie)
        yield client
