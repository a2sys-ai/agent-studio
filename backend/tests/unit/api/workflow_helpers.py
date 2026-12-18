import asyncio

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from studio.api.deps import SESSION_USER
from studio.database.tables import Role, User
from studio.main import create_app

MEMBER = {"email": "user@example.com", "name": "User", "picture_url": None, "role": "member"}
OTHER = {**MEMBER, "email": "other@example.com"}
OWNER = {**MEMBER, "email": "admin@example.com", "role": "admin"}
VIEWER = {**MEMBER, "role": "viewer"}


def signed_in(identity: dict, app: FastAPI | None = None) -> TestClient:
    """A client with an identity planted in its session.

    Given app, it enters that app (same DB) as another identity. It does not open the app's
    lifespan again, so use it only while the client that created the app is open.
    """
    shared = app is not None
    app = app or create_app()
    mounted = {getattr(route, "path", "") for route in app.routes}

    if "/_sign-in" not in mounted:

        @app.post("/_sign-in", include_in_schema=False)
        async def sign_in_stub(request: Request) -> dict[str, bool]:
            request.session[SESSION_USER] = await request.json()
            return {"ok": True}

    client = TestClient(app)
    if not shared:
        client.__enter__()
    client.post("/_sign-in", json=identity)
    return client


def register(app: FastAPI, *identities: dict) -> None:
    """A users row. Only Google login creates one, so caller and external tests insert it."""

    async def _add() -> None:
        async with app.state.session_factory() as session:
            for identity in identities:
                session.add(
                    User(
                        email=identity["email"], name=identity["name"], role=Role(identity["role"])
                    )
                )
            await session.commit()

    asyncio.run(_add())
