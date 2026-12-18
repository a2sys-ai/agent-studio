import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from studio.api.deps import DEMO_USER
from studio.core.config import get_settings
from studio.database.tables import Role
from studio.main import create_app

POSTGRES_URL = "postgresql+asyncpg://studio:pw@10.0.0.1:5432/studio_dev"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in (
        "ENV",
        "DATABASE_URL",
        "GOOGLE_CLIENT_ID",
        "GOOGLE_CLIENT_SECRET",
        "SESSION_SECRET",
        "PUBLIC_BASE_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_demo_lets_anyone_in_as_the_demo_user(monkeypatch):
    """A preview must be viewable without login; there is no cookie and no Secret."""
    monkeypatch.setenv("ENV", "demo")

    with TestClient(create_app()) as client:
        response = client.get("/api/auth/me")

    assert response.status_code == 200
    assert response.json() == {
        "email": DEMO_USER.email,
        "name": DEMO_USER.name,
        "picture_url": None,
        "role": "viewer",
        "demo": True,
        "signed_in_with": "google",
    }


def test_demo_user_is_a_viewer():
    # Someone entering via demo gets no more permission than needed.
    assert DEMO_USER.role is Role.VIEWER


def test_demo_does_not_engage_against_a_real_database(monkeypatch):
    """ENV alone must not open authentication; an ephemeral DB is also required."""
    monkeypatch.setenv("ENV", "demo")
    monkeypatch.setenv("DATABASE_URL", POSTGRES_URL)

    with TestClient(create_app()) as client:
        response = client.get("/api/auth/me")

    assert response.status_code == 401


def test_local_without_a_session_also_gets_the_demo_user(monkeypatch):
    """`make dev` without OAuth settings must not get stuck on the login screen."""
    monkeypatch.setenv("ENV", "local")

    with TestClient(create_app()) as client:
        response = client.get("/api/auth/me")

    assert response.status_code == 200
    assert response.json()["demo"] is True


def test_local_does_not_engage_against_a_real_database(monkeypatch):
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setenv("DATABASE_URL", POSTGRES_URL)

    with TestClient(create_app()) as client:
        assert client.get("/api/auth/me").status_code == 401


def test_real_user_is_not_marked_as_demo(monkeypatch):
    """If the demo flag leaked into a real login, the screen would show a false banner."""
    from studio.api.deps import SESSION_USER

    monkeypatch.setenv("ENV", "local")
    monkeypatch.setenv("SESSION_SECRET", "s" * 32)
    app = create_app()

    @app.post("/_sign-in", include_in_schema=False)
    def sign_in_stub(request: Request) -> dict[str, bool]:
        request.session[SESSION_USER] = {
            "email": "user@example.com",
            "name": "User",
            "picture_url": None,
            "role": "owner",
        }
        return {"ok": True}

    with TestClient(app) as client:
        client.post("/_sign-in")
        body = client.get("/api/auth/me").json()

    assert body["demo"] is False
    assert body["role"] == "owner"


def test_callback_without_parameters_goes_back_to_the_login_screen(monkeypatch):
    """A top-level navigation, so send the user back to the screen instead of a 422."""
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setenv("SESSION_SECRET", "s" * 32)
    # The callback's dependency requires OAuth settings. A server without them never receives
    # a callback, so the test supplies them.
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "123-abc.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "GOCSPX-x")

    with TestClient(create_app()) as client:
        response = client.get("/api/auth/callback", follow_redirects=False)

    assert response.status_code == 307
    assert response.headers["location"] == "/login?error=invalid_request"
