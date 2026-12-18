import httpx
from fastapi.testclient import TestClient

from studio.main import create_app


def test_turned_off_there_is_no_login_route_and_no_password_method(monkeypatch):
    monkeypatch.setenv("PASSWORD_AUTH_ENABLED", "false")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "123-abc.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "GOCSPX-x")

    with TestClient(create_app(static_dir=None)) as client:
        login = client.post("/api/auth/password/login", json={"email": "a@b.c", "password": "x"})
        methods = client.get("/api/auth/methods")

    assert login.status_code == 404
    assert methods.json() == {"methods": ["google"], "signup_methods": []}


def test_turned_off_google_sign_in_still_goes_to_google(monkeypatch):
    monkeypatch.setenv("PASSWORD_AUTH_ENABLED", "false")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "123-abc.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "GOCSPX-x")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://testserver")

    with TestClient(create_app()) as client:
        response = client.get("/api/auth/login", follow_redirects=False)

    assert response.status_code == 307
    assert httpx.URL(response.headers["location"]).host == "accounts.google.com"


def test_turned_on_the_methods_list_has_password():
    with TestClient(create_app()) as client:
        assert client.get("/api/auth/methods").json() == {
            "methods": ["password"],
            "signup_methods": ["password"],
        }


def test_a_deployed_server_with_no_sign_in_method_refuses_to_start(monkeypatch):
    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://studio:pw@127.0.0.1:1/nowhere")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://studio.example.com")
    monkeypatch.setenv("ENCRYPTION_KEY", "2pYv5-QJPWDPunJq-zK_wWv7b6VwOE5ihjezWOOpPOw=")
    monkeypatch.setenv("PASSWORD_AUTH_ENABLED", "false")

    app = create_app()
    try:
        with TestClient(app):
            raise AssertionError("the server started")
    except RuntimeError as exc:
        assert "No sign-in method is turned on" in str(exc)


def test_startup_hooks_run_after_the_tables_exist():
    seen = []

    async def hook(app):
        async with app.state.session_factory() as session:
            from sqlalchemy import text

            seen.append(await session.scalar(text("select count(*) from users")))

    app = create_app()
    app.state.startup_hooks.append(hook)
    with TestClient(app):
        pass

    assert len(seen) == 1
