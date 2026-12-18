import base64
import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from conftest import TEST_ENCRYPTION_KEY
from studio.api.auth import CALLBACK_PATH, get_google_client
from studio.core.config import get_settings
from studio.main import create_app
from studio.providers.google import TOKEN_URL, USERINFO_URL, GoogleClient
from studio.services import auth as auth_service

PROFILE = {
    "email": "user@example.com",
    "sub": "108",
    "email_verified": True,
    "name": "User",
    "picture": "https://p/1",
    # Workspace account marker; sign_in rejects a token without it.
    "hd": "example.com",
}


@pytest.fixture(autouse=True)
def _local_oauth(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "123-abc.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "GOCSPX-x")
    monkeypatch.setenv("SESSION_SECRET", "s" * 32)
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://testserver")
    # A different value in the shell would skew the domain check, so the test pins it.
    monkeypatch.setenv("ALLOWED_EMAIL_DOMAIN", "example.com")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


REFRESH_TOKEN = "1//rt-plain-refresh-token"
GRANTED_SCOPE = " ".join(
    (
        "openid",
        "https://www.googleapis.com/auth/userinfo.email",
        "https://www.googleapis.com/auth/userinfo.profile",
    )
)


def _app(
    profile: dict | None = None,
    token_status: int = 200,
    token_exc: Exception | None = None,
    refresh_token: str | None = REFRESH_TOKEN,
    scope: str = GRANTED_SCOPE,
):
    app = create_app()

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == TOKEN_URL:
            if token_exc is not None:
                raise token_exc
            if token_status != 200:
                return httpx.Response(token_status, json={"error": "invalid_grant"})
            body = {"access_token": "at-1", "scope": scope}
            if refresh_token:
                body["refresh_token"] = refresh_token
            return httpx.Response(200, json=body)
        if str(request.url) == USERINFO_URL:
            return httpx.Response(200, json=profile or PROFILE)
        raise AssertionError(f"예상하지 않은 호출: {request.url}")

    async def stub():
        async with GoogleClient(
            client_id="id", client_secret="secret", transport=httpx.MockTransport(handler)
        ) as google:
            yield google

    app.dependency_overrides[get_google_client] = stub

    return app


def _sign_in(client: TestClient) -> httpx.Response:
    state = httpx.URL(
        client.get("/api/auth/login", follow_redirects=False).headers["location"]
    ).params["state"]
    return client.get(CALLBACK_PATH, params={"code": "c-1", "state": state}, follow_redirects=False)


def test_login_redirects_to_google_and_remembers_the_state():
    with TestClient(_app()) as client:
        response = client.get("/api/auth/login", follow_redirects=False)

    assert response.status_code == 307
    target = httpx.URL(response.headers["location"])
    assert target.host == "accounts.google.com"
    assert target.params["redirect_uri"] == f"http://testserver{CALLBACK_PATH}"
    assert target.params["state"]


def test_callback_signs_in_and_me_returns_the_user():
    with TestClient(_app()) as client:
        state = httpx.URL(
            client.get("/api/auth/login", follow_redirects=False).headers["location"]
        ).params["state"]

        callback = client.get(
            CALLBACK_PATH, params={"code": "c-1", "state": state}, follow_redirects=False
        )
        assert callback.status_code == 307
        assert callback.headers["location"] == "/"

        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json() == {
            "email": "user@example.com",
            "name": "User",
            "picture_url": "https://p/1",
            "role": "admin",
            "demo": False,
            "signed_in_with": "google",
        }


def test_me_is_401_without_a_session(monkeypatch):
    # Without sqlite there is no demo bypass even locally, so /me without a session is 401.
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://studio:pw@10.0.0.1:5432/studio_dev")
    get_settings.cache_clear()

    with TestClient(_app()) as client:
        response = client.get("/api/auth/me")

    assert response.status_code == 401
    assert response.json()["code"] == "sign_in_required"


def test_callback_rejects_a_mismatched_state():
    with TestClient(_app()) as client:
        client.get("/api/auth/login", follow_redirects=False)

        response = client.get(
            CALLBACK_PATH, params={"code": "c-1", "state": "forged"}, follow_redirects=False
        )

    assert response.headers["location"] == "/login?error=state_mismatch"
    assert "session=" not in response.headers.get("set-cookie", "").replace("session=null", "")


def test_callback_rejects_an_outside_domain():
    outsider = {**PROFILE, "email": "someone@gmail.com"}
    with TestClient(_app(profile=outsider)) as client:
        state = httpx.URL(
            client.get("/api/auth/login", follow_redirects=False).headers["location"]
        ).params["state"]

        response = client.get(
            CALLBACK_PATH, params={"code": "c-1", "state": state}, follow_redirects=False
        )

    assert response.headers["location"] == "/login?error=not_allowed"


def test_callback_with_a_non_ascii_state_is_a_mismatch_not_a_500():
    """compare_digest raises TypeError on non-ASCII when comparing two str values."""
    with TestClient(_app()) as client:
        client.get("/api/auth/login", follow_redirects=False)

        response = client.get(
            CALLBACK_PATH, params={"code": "c-1", "state": "é"}, follow_redirects=False
        )

    assert response.headers["location"] == "/login?error=state_mismatch"


def test_a_google_timeout_also_goes_back_to_the_login_screen():
    """httpx errors are not GoogleAuthError; missing them shows a raw 500 in the browser."""
    with TestClient(_app(token_exc=httpx.ConnectTimeout("token endpoint unreachable"))) as client:
        state = httpx.URL(
            client.get("/api/auth/login", follow_redirects=False).headers["location"]
        ).params["state"]

        response = client.get(
            CALLBACK_PATH, params={"code": "c-1", "state": state}, follow_redirects=False
        )

    assert response.headers["location"] == "/login?error=exchange_failed"


def test_callback_reports_a_google_failure_on_the_login_screen():
    with TestClient(_app(token_status=400)) as client:
        state = httpx.URL(
            client.get("/api/auth/login", follow_redirects=False).headers["location"]
        ).params["state"]

        response = client.get(
            CALLBACK_PATH, params={"code": "stale", "state": state}, follow_redirects=False
        )

    assert response.headers["location"] == "/login?error=exchange_failed"


def test_logout_clears_the_session():
    with TestClient(_app()) as client:
        state = httpx.URL(
            client.get("/api/auth/login", follow_redirects=False).headers["location"]
        ).params["state"]
        client.get(CALLBACK_PATH, params={"code": "c-1", "state": state}, follow_redirects=False)
        assert client.get("/api/auth/me").status_code == 200

        assert client.post("/api/auth/logout").status_code == 204
        # With local+sqlite an empty session falls back to demo, so the demo flag shows the
        # signed-in identity was cleared.
        assert client.get("/api/auth/me").json()["demo"] is True


def test_session_cookie_is_hardened():
    with TestClient(_app()) as client:
        state = httpx.URL(
            client.get("/api/auth/login", follow_redirects=False).headers["location"]
        ).params["state"]
        response = client.get(
            CALLBACK_PATH, params={"code": "c-1", "state": state}, follow_redirects=False
        )

    cookie = response.headers.get("set-cookie", "")
    assert "httponly" in cookie.lower()
    assert "samesite=lax" in cookie.lower()


def test_callback_failures_send_the_browser_back_to_the_login_screen():
    """The callback is a top-level navigation; rendering JSON would show it in the address bar."""
    with TestClient(_app()) as client:
        response = client.get(
            CALLBACK_PATH, params={"code": "c-1", "state": "forged"}, follow_redirects=False
        )

    assert response.status_code == 307
    assert response.headers["location"] == "/login?error=state_mismatch"


def test_consent_denied_also_goes_back_to_the_login_screen():
    """When the user cancels on Google's consent screen, only error comes back."""
    with TestClient(_app()) as client:
        response = client.get(
            CALLBACK_PATH, params={"error": "access_denied"}, follow_redirects=False
        )

    assert response.status_code == 307
    assert response.headers["location"].startswith("/login?error=")


def test_cookie_is_secure_outside_local(monkeypatch):
    """https_only depends on ENV, so checking only local would leave this flag unverified."""
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://studio:pw@10.0.0.1:5432/studio_dev")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://agent-studio-dev.internal.example.com")
    monkeypatch.setenv("ENCRYPTION_KEY", TEST_ENCRYPTION_KEY)
    get_settings.cache_clear()

    with TestClient(_app()) as client:
        response = client.get("/api/auth/login", follow_redirects=False)

    assert "secure" in response.headers["set-cookie"].lower()


def test_cookie_is_not_secure_locally():
    with TestClient(_app()) as client:
        response = client.get("/api/auth/login", follow_redirects=False)

    # Local runs over http; with secure set, the browser drops the cookie.
    assert "secure" not in response.headers["set-cookie"].lower()


def test_session_cookie_never_carries_the_refresh_token():
    """The Starlette session cookie is only signed; anyone can read it by decoding base64."""
    with TestClient(_app()) as client:
        response = _sign_in(client)

    cookie = client.cookies["session"]
    payload = cookie.split(".")[0]
    decoded = base64.b64decode(payload + "=" * (-len(payload) % 4)).decode()
    assert response.headers["location"] == "/"
    assert "user@example.com" in decoded
    assert REFRESH_TOKEN not in decoded
    assert "refresh_token" not in decoded


@pytest.mark.parametrize(
    ("override", "check"),
    [
        ({"email_verified": False}, "email_verified"),
        ({"email": "user@gmail.com"}, "domain"),
        ({"hd": "other.ai"}, "hd"),
        ({"hd": None}, "hd"),
    ],
)
def test_a_refused_account_goes_back_to_login_and_the_log_names_the_check(caplog, override, check):
    """The response carries no reason; the failed check is logged so operators can trace queries."""
    # The app replaces the root handler at startup, so attach caplog to the service logger.
    auth_service.logger.addHandler(caplog.handler)
    caplog.set_level(logging.WARNING, logger=auth_service.logger.name)
    try:
        with TestClient(_app(profile={**PROFILE, **override})) as client:
            response = _sign_in(client)
    finally:
        auth_service.logger.removeHandler(caplog.handler)

    assert response.status_code in (302, 307)
    assert response.headers["location"] == "/login?error=not_allowed"
    refusals = [r.getMessage() for r in caplog.records if r.name == auth_service.logger.name]
    assert refusals == [
        f"sign-in refused by {check} check: {override.get('email', PROFILE['email'])}"
    ]


def test_callback_with_fewer_granted_scopes_signs_in():
    with TestClient(_app(scope="openid https://www.googleapis.com/auth/userinfo.email")) as client:
        response = _sign_in(client)
        me = client.get("/api/auth/me")

    assert response.headers["location"] == "/"
    assert me.json()["email"] == "user@example.com"


def test_an_empty_allowed_domain_lets_a_personal_account_in(monkeypatch):
    monkeypatch.setenv("ALLOWED_EMAIL_DOMAIN", "")
    get_settings.cache_clear()
    personal = {**PROFILE, "email": "someone@gmail.com", "hd": None}

    with TestClient(_app(profile=personal)) as client:
        login = client.get("/api/auth/login", follow_redirects=False)
        response = _sign_in(client)
        me = client.get("/api/auth/me")

    assert "hd" not in httpx.URL(login.headers["location"]).params
    assert response.headers["location"] == "/"
    assert me.json()["email"] == "someone@gmail.com"


def test_methods_lists_google_when_its_oauth_client_is_set(monkeypatch):
    monkeypatch.setenv("PASSWORD_AUTH_ENABLED", "false")
    with TestClient(_app()) as client:
        response = client.get("/api/auth/methods")

    assert response.status_code == 200
    assert response.json() == {"methods": ["google"], "signup_methods": []}


def test_without_google_values_methods_leaves_google_out(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "")
    get_settings.cache_clear()

    with TestClient(_app()) as client:
        response = client.get("/api/auth/methods")

    assert response.status_code == 200
    assert "google" not in response.json()["methods"]


def test_without_google_values_login_goes_back_to_the_login_screen(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "")
    get_settings.cache_clear()

    with TestClient(_app()) as client:
        response = client.get("/api/auth/login", follow_redirects=False)

    assert response.status_code == 307
    assert response.headers["location"] == "/login?error=unavailable"


def test_methods_lists_github_after_google_when_both_are_set(monkeypatch):
    monkeypatch.setenv("PASSWORD_AUTH_ENABLED", "false")
    for name in (
        "GITHUB_APP_ID",
        "GITHUB_APP_PRIVATE_KEY",
        "GITHUB_APP_WEBHOOK_SECRET",
        "GITHUB_APP_CLIENT_ID",
        "GITHUB_APP_CLIENT_SECRET",
        "GITHUB_APP_SLUG",
    ):
        monkeypatch.setenv(name, "x")
    get_settings.cache_clear()

    with TestClient(_app()) as client:
        response = client.get("/api/auth/methods")

    assert response.json() == {"methods": ["google", "github"], "signup_methods": []}


def test_a_session_from_before_a_deletion_stays_out_after_the_same_email_signs_in_again():
    profile = dict(PROFILE)
    app = _app(profile)
    with TestClient(app) as admin:
        _sign_in(admin)
        profile.update(email="other@example.com", sub="109", name="Other")
        old = TestClient(app)
        _sign_in(old)
        old_cookies = dict(old.cookies)
        assert old.get("/api/auth/me").status_code == 200

        assert admin.delete("/api/users/other@example.com").status_code == 204
        again = TestClient(app)
        _sign_in(again)

        assert again.get("/api/auth/me").status_code == 200
        assert TestClient(app, cookies=old_cookies).get("/api/auth/me").status_code == 401
