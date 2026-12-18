import asyncio
import base64
import json
import os
from collections.abc import Awaitable, Callable

from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from sqlalchemy.ext.asyncio import AsyncSession

from studio.database.base import build_engine, build_session_factory
from studio.main import create_app

EMAIL = "admin@example.com"
PASSWORD = "correct horse battery"
OTHER_PASSWORD = "another long passphrase"
WRONG = "wrong password!"


def login(client: TestClient, password: str = PASSWORD, email: str = EMAIL):
    return client.post("/api/auth/password/login", json={"email": email, "password": password})


def run_on_database(work: Callable[[AsyncSession], Awaitable[object]]):
    """Run `work(session)` against the test database. The app must be stopped or idle."""

    async def go():
        engine = build_engine(os.environ["DATABASE_URL"])
        try:
            async with build_session_factory(engine)() as session:
                result = await work(session)
                await session.commit()
                return result
        finally:
            await engine.dispose()

    return asyncio.run(go())


def new_client() -> TestClient:
    return TestClient(create_app())


def signed_cookie(email: str, signed_in_with: str) -> str:
    user = {
        "email": email,
        "name": "x",
        "picture_url": None,
        "role": "member",
        "signed_in_with": signed_in_with,
    }
    data = base64.b64encode(json.dumps({"user": user}).encode())
    return TimestampSigner("s" * 32).sign(data).decode()
