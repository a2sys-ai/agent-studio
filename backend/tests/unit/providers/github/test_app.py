import base64
import hashlib
import hmac
import json

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from studio.providers.github import (
    GitHubAppClient,
    GitHubError,
    GitHubForbidden,
    GitHubNotFound,
    GitHubUnprocessable,
    app_jwt,
    signature_matches,
)

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = KEY.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
).decode()


NEXT_PAGE = "https://api.github.com/app/hook/deliveries?per_page=100&cursor=v1_9"


def _unb64(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _client(handler) -> GitHubAppClient:
    return GitHubAppClient(transport=httpx.MockTransport(handler))


def test_app_jwt_is_signed_by_the_app_key_and_lives_under_ten_minutes():
    token = app_jwt("12345", PEM, now=1_000_000)
    header, claims, signature = token.split(".")

    KEY.public_key().verify(
        _unb64(signature), f"{header}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256()
    )
    body = json.loads(_unb64(claims))
    assert body["iss"] == "12345"
    assert body["iat"] < 1_000_000
    assert body["exp"] - body["iat"] <= 600


def test_signature_matches_only_the_hmac_of_the_exact_body():
    body = b'{"action":"labeled"}'
    good = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()

    assert signature_matches("s3cret", body, good)
    assert not signature_matches("s3cret", body + b" ", good)
    assert not signature_matches("other", body, good)
    assert not signature_matches("s3cret", body, None)
    assert not signature_matches("s3cret", body, good.removeprefix("sha256="))


async def test_installation_token_is_narrowed_to_the_given_repositories_and_permissions():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/app/installations/77/access_tokens"
        assert request.headers["Authorization"] == "Bearer jwt-1"
        seen.update(json.loads(request.content))
        return httpx.Response(201, json={"token": "ghs_x", "expires_at": "2026-11-13T10:00:00Z"})

    async with _client(handler) as github:
        token = await github.create_installation_token(
            "jwt-1", 77, repository_ids=[1, 2], permissions={"contents": "write"}
        )

    assert token.token == "ghs_x"
    assert seen == {"repository_ids": [1, 2], "permissions": {"contents": "write"}}


async def test_create_label_reports_an_existing_label_as_false():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            422, json={"message": "Validation Failed", "errors": [{"code": "already_exists"}]}
        )

    async with _client(handler) as github:
        assert await github.create_label("t", "o/r", "agent:x", "1f6feb", "d") is False


async def test_create_label_keeps_other_422_as_an_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"errors": [{"code": "invalid", "field": "name"}]})

    async with _client(handler) as github:
        with pytest.raises(GitHubUnprocessable):
            await github.create_label("t", "o/r", "agent:" + "x" * 60, "1f6feb", "d")


async def test_status_codes_become_distinct_errors():
    codes = iter([404, 403, 500])

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(next(codes), json={})

    async with _client(handler) as github:
        with pytest.raises(GitHubNotFound):
            await github.repository_installation("j", "o/r")
        with pytest.raises(GitHubForbidden):
            await github.repository_installation("j", "o/r")
        with pytest.raises(GitHubError):
            await github.repository_installation("j", "o/r")


async def test_hook_deliveries_returns_the_next_cursor_from_the_link_header():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/app/hook/deliveries"
        return httpx.Response(
            200,
            json=[
                {
                    "id": 9,
                    "guid": "g-1",
                    "delivered_at": "2026-11-13T01:00:00Z",
                    "status_code": 502,
                    "redelivery": False,
                }
            ],
            headers={"link": f'<{NEXT_PAGE}>; rel="next"'},
        )

    async with _client(handler) as github:
        deliveries, cursor = await github.hook_deliveries("jwt")

    assert [d.guid for d in deliveries] == ["g-1"]
    assert deliveries[0].status_code == 502
    assert cursor == "v1_9"


async def test_installation_repositories_follows_pages():
    pages = {
        1: [{"id": i, "full_name": f"o/r{i}"} for i in range(100)],
        2: [{"id": 100, "full_name": "o/r100"}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        return httpx.Response(200, json={"repositories": pages[page]})

    async with _client(handler) as github:
        repos = await github.installation_repositories("t", 5)

    assert len(repos) == 101
    assert repos[-1].full_name == "o/r100"
    assert repos[0].installation_id == 5


async def test_exchange_code_refusal_is_an_error_without_the_token():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/login/oauth/access_token"
        return httpx.Response(200, json={"error": "bad_verification_code"})

    async with _client(handler) as github:
        with pytest.raises(GitHubError, match="bad_verification_code"):
            await github.exchange_code("cid", "secret", "code", "https://s/cb", "verifier")
