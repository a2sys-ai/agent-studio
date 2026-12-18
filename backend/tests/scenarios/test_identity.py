"""Identity Epic: OAuth login, domain rejection, roles, personal tokens and provider keys."""

from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from .helpers import ADMIN, MEMBER, expect, require_routes

pytestmark = pytest.mark.scenario


def test_identity(scenario_client, monkeypatch):
    client = scenario_client
    client.cookies.clear()
    login = client.get("/api/auth/login", follow_redirects=False)
    assert login.status_code == 307, login.text

    from studio.api.auth import get_google_client
    from studio.providers.google import GoogleClient

    profile = {
        "email": ADMIN,
        "sub": "scenario-admin",
        "email_verified": True,
        "name": "Scenario Admin",
        "hd": "example.com",
    }

    def oauth(request):
        if request.url.path == "/token":
            return httpx.Response(
                200,
                json={
                    "access_token": "test-access",
                    "scope": "openid email profile",
                },
            )
        return httpx.Response(200, json=profile)

    async def google():
        async with GoogleClient(
            client_id="scenario", client_secret="scenario", transport=httpx.MockTransport(oauth)
        ) as provider:
            yield provider

    client.app.dependency_overrides[get_google_client] = google

    def sign_in():
        start = client.get("/api/auth/login", follow_redirects=False)
        assert start.status_code == 307, start.text
        state = httpx.URL(start.headers["location"]).params["state"]
        return client.get(
            "/api/auth/callback",
            params={"code": "test-code", "state": state},
            follow_redirects=False,
        )

    assert sign_in().headers["location"] == "/"
    assert expect(client.get("/api/auth/me"))["email"] == ADMIN
    assert expect(client.patch(f"/api/users/{MEMBER}", json={"role": "viewer"}))["role"] == "viewer"
    roles = {row["email"]: row["role"] for row in expect(client.get("/api/users"))}
    assert roles.get(MEMBER) == "viewer"

    expect(client.post("/api/auth/logout"), 204)
    expect(client.get("/api/auth/me"), 401)
    profile.update(email="outsider@elsewhere.example", sub="outsider", hd="elsewhere.example")
    assert "error=not_allowed" in sign_in().headers["location"]

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from studio.core.config import get_settings
    from studio.providers.github import GitHubAppClient
    from studio.services import github_app

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_key = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    for name, value in {
        "GITHUB_APP_ID": "12345",
        "GITHUB_APP_PRIVATE_KEY": private_key,
        "GITHUB_APP_WEBHOOK_SECRET": "scenario-webhook",
        "GITHUB_APP_CLIENT_ID": "scenario-client",
        "GITHUB_APP_CLIENT_SECRET": "scenario-secret",
        "GITHUB_APP_SLUG": "scenario-studio",
    }.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()

    def github(request):
        if request.url.path == "/login/oauth/access_token":
            return httpx.Response(200, json={"access_token": "scenario-github-token"})
        assert request.url.path == "/user"
        return httpx.Response(200, json={"id": 12345, "login": "scenario-user", "name": "Scenario"})

    monkeypatch.setattr(
        github_app, "client", lambda: GitHubAppClient(transport=httpx.MockTransport(github))
    )
    start = client.get("/api/auth/github/login", follow_redirects=False)
    assert start.status_code == 307, start.text
    state = httpx.URL(start.headers["location"]).params["state"]
    signed_in = client.get(
        "/api/auth/github/callback", params={"code": "test", "state": state}, follow_redirects=False
    )
    assert signed_in.status_code == 307 and signed_in.headers["location"] == "/"
    assert expect(client.get("/api/auth/me"))["signed_in_with"] == "github"


def test_identity_keys_and_tokens(scenario_client):
    client = scenario_client
    require_routes(client, "Identity keys", ["/api/me/api-tokens", "/api/me/api-keys"])

    from studio.api.api_keys import get_llm_client
    from studio.database.base import naive_utcnow
    from studio.database.tables import ApiToken
    from studio.providers.llm.openai_compatible import LlmClient

    async def llm():
        async with LlmClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"data": [{"id": "model"}]})
            )
        ) as provider:
            yield provider

    client.app.dependency_overrides[get_llm_client] = llm

    token = expect(
        client.post("/api/me/api-tokens", json={"name": "smoke", "expires_in_days": 30}), 201
    )
    headers = {"Authorization": f"Bearer {token['token']}"}
    assert expect(client.get("/api/auth/me", headers=headers))["email"] == ADMIN
    expect(client.delete(f"/api/me/api-tokens/{token['id']}"), 204)
    expect(client.get("/api/auth/me", headers=headers), 401)
    expired = expect(
        client.post("/api/me/api-tokens", json={"name": "expired", "expires_in_days": 30}), 201
    )

    async def expire():
        async with client.app.state.session_factory() as session:
            row = await session.scalar(select(ApiToken).where(ApiToken.name == "expired"))
            row.expires_at = naive_utcnow() - timedelta(seconds=1)
            await session.commit()

    client.portal.call(expire)
    expect(client.get("/api/auth/me", headers={"Authorization": f"Bearer {expired['token']}"}), 401)
    root = "/api/me/api-keys"
    payload = {
        "api_key": "test-key-created-in-scenario",
        "base_url": "https://model.example.com/v1",
    }
    expect(client.put(f"{root}/smoke", json=payload))
    assert "smoke" in [row["provider"] for row in expect(client.get(root))]
    expect(client.put(f"{root}/smoke", json=payload | {"api_key": "test-replacement"}))
    expect(client.delete(f"{root}/smoke"), 204)
    assert expect(client.get(root)) == []
