import httpx
import pytest

from studio.providers.google import (
    TOKEN_URL,
    USERINFO_URL,
    GoogleAuthError,
    GoogleClient,
    GoogleGrant,
    GoogleProfile,
    authorization_url,
)

CLIENT_ID = "123-abc.apps.googleusercontent.com"
REDIRECT = "http://localhost:8000/api/auth/callback"


def test_authorization_url_carries_the_state_and_scopes():
    url = authorization_url(
        client_id=CLIENT_ID, redirect_uri=REDIRECT, state="s-1", hosted_domain="example.com"
    )

    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    query = httpx.URL(url).params
    assert query["client_id"] == CLIENT_ID
    assert query["redirect_uri"] == REDIRECT
    assert query["state"] == "s-1"
    assert query["response_type"] == "code"
    # Narrows the account chooser to the domain; it does not replace the server-side check.
    assert query["hd"] == "example.com"
    assert "openid" in query["scope"] and "email" in query["scope"]
    assert query["prompt"] == "select_account"
    assert "login_hint" not in query


def test_authorization_url_asks_only_for_sign_in_scopes_without_offline_access():
    query = httpx.URL(
        authorization_url(client_id=CLIENT_ID, redirect_uri=REDIRECT, state="s-1")
    ).params

    assert query["scope"] == "openid email profile"
    assert "access_type" not in query


def _client(handler) -> GoogleClient:
    return GoogleClient(
        client_id=CLIENT_ID,
        client_secret="GOCSPX-x",
        transport=httpx.MockTransport(handler),
    )


async def test_exchange_code_returns_the_profile_and_the_granted_scopes():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == TOKEN_URL:
            seen["token_body"] = request.content.decode()
            return httpx.Response(
                200,
                json={
                    "access_token": "at-1",
                    "scope": "openid email",
                },
            )
        if str(request.url) == USERINFO_URL:
            seen["auth"] = request.headers["authorization"]
            return httpx.Response(
                200,
                json={
                    "email": "user@example.com",
                    "sub": "108",
                    "email_verified": True,
                    "name": "User",
                    "picture": "https://p/1",
                },
            )
        raise AssertionError(f"예상하지 않은 호출: {request.url}")

    async with _client(handler) as google:
        grant = await google.exchange_code(code="c-1", redirect_uri=REDIRECT)

    assert grant == GoogleGrant(
        profile=GoogleProfile(
            email="user@example.com",
            subject="108",
            email_verified=True,
            name="User",
            picture_url="https://p/1",
        ),
        scopes=("openid", "email"),
    )
    assert "code=c-1" in seen["token_body"]
    assert "grant_type=authorization_code" in seen["token_body"]
    assert seen["auth"] == "Bearer at-1"


async def test_token_endpoint_failure_becomes_google_auth_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_grant"})

    async with _client(handler) as google:
        with pytest.raises(GoogleAuthError, match="invalid_grant"):
            await google.exchange_code(code="stale", redirect_uri=REDIRECT)


async def test_missing_access_token_becomes_google_auth_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"id_token": "only-this"})

    async with _client(handler) as google:
        with pytest.raises(GoogleAuthError):
            await google.exchange_code(code="c-1", redirect_uri=REDIRECT)


async def test_userinfo_without_a_sub_becomes_google_auth_error():
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == TOKEN_URL:
            return httpx.Response(200, json={"access_token": "at-1"})
        return httpx.Response(200, json={"email": "user@example.com", "email_verified": True})

    async with _client(handler) as google:
        with pytest.raises(GoogleAuthError, match="sub"):
            await google.exchange_code(code="c-1", redirect_uri=REDIRECT)
