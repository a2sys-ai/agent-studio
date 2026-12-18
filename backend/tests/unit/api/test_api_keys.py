import socket

import httpx
import pytest
from fastapi.testclient import TestClient

from studio.api.api_keys import INVALID_BASE_URL, PRIVATE_BASE_URL, get_llm_client
from studio.core.config import get_settings
from studio.main import create_app
from studio.providers.llm.openai_compatible import LlmClient


@pytest.fixture(autouse=True)
def _demo_env(monkeypatch):
    """demo passes without login as DEMO_USER, since the owner comes from the session;
    authentication itself is covered by the auth tests."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("ENCRYPTION_KEY", raising=False)
    monkeypatch.setenv("ENV", "demo")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


# Addresses of the names the tests use; any other name resolves to a public address. With real
# DNS, the public-address tests would split where a local resolver returns private addresses.
RESOLVED = {"localhost": "127.0.0.1", "gw.internal": "10.0.0.5"}
PUBLIC_ADDRESS = "8.8.8.8"


@pytest.fixture(autouse=True)
def _resolver(monkeypatch):
    def getaddrinfo(host, port, *args, **kwargs):
        # Encode the name with IDNA as the real `getaddrinfo` does: an empty label or one over 63
        # characters raises `UnicodeError` here.
        host.encode("idna")
        address = RESOLVED.get(host, PUBLIC_ADDRESS)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port or 0))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


def _accept_everything(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"data": []})


def _app(handler=_accept_everything):
    """An app with only the provider-side responses swapped; the same seam as the GoogleClient and
    GitHubClient tests."""
    app = create_app()

    async def stub():
        async with LlmClient(transport=httpx.MockTransport(handler)) as llm:
            yield llm

    app.dependency_overrides[get_llm_client] = stub
    return app


def _providers(client: TestClient) -> list[str]:
    """Stored provider names. Ephemeral environments already hold one key the seed added."""
    return [key["provider"] for key in client.get("/api/me/api-keys").json()]


def _put(client: TestClient, provider: str = "anthropic", **overrides):
    # An anthropic key registers only together with the issuing account's email.
    account = {"account_email": "issuer@example.com"} if provider == "anthropic" else {}
    payload = {"api_key": "sk-ant-secret-Q4dA"} | account | overrides
    return client.put(f"/api/me/api-keys/{provider}", json=payload)


def test_put_then_get_shows_the_hint_and_never_the_key():
    with TestClient(_app()) as client:
        saved = _put(client)
        assert saved.status_code == 200

        body = saved.json()
        assert body["provider"] == "anthropic"
        assert body["key_hint"] == "Q4dA"

        listed = client.get("/api/me/api-keys")
        assert listed.status_code == 200

        # write-only: neither the plaintext nor the ciphertext appears in any response.
        for response in (saved, listed):
            assert "sk-ant-secret-Q4dA" not in response.text
            assert "ciphertext" not in response.text


def test_anthropics_name_on_a_gateway_address_registers():
    """Registering the name `anthropic` with the address of an OpenAI-compatible gateway serving
    Claude. Submission accepts only that combination for runtimes that need an OpenAI-compatible
    endpoint (`start_run` in services/runs.py), so if it cannot be created here users have no way
    left.

    The gateway takes a bearer token; sending only `x-api-key` by name would make the request
    unauthenticated and block this registration."""
    seen = {}

    def gateway(request: httpx.Request) -> httpx.Response:
        seen["authorization"] = request.headers.get("authorization")
        if seen["authorization"] is None:
            return httpx.Response(401, json={"error": "no credentials"})
        return httpx.Response(200, json={"data": [{"id": "claude-sonnet-5"}]})

    with TestClient(_app(gateway)) as client:
        saved = _put(client, base_url="https://gateway.invalid")

    assert saved.status_code == 200, saved.text
    assert saved.json()["base_url"] == "https://gateway.invalid"
    assert seen["authorization"] == "Bearer sk-ant-secret-Q4dA"


def test_base_url_round_trips():
    with TestClient(_app()) as client:
        saved = _put(client, provider="openrouter", base_url="https://llm-proxy.example.com/or")

        assert saved.json()["base_url"] == "https://llm-proxy.example.com/or"


def test_a_provider_with_an_official_endpoint_stores_it_without_being_asked():
    """Without an address, validation still checks the key against the official endpoint. That
    address must be stored, because runs cannot rebuild it: the value is read in a Job pod outside
    this process, and only the string left in this row goes there (`_base_url_env` in
    `services/runs.py`)."""
    with TestClient(_app()) as client:
        saved = _put(client, provider="openai", api_key="sk-openai-Q4dA")

        assert saved.json()["base_url"] == "https://api.openai.com"


def test_the_public_list_provider_stores_its_official_endpoint_too():
    """Only this name is not dropped. Even when filled, the model list reads the public catalog:
    what decides is the destination, not the name, and a registration pointing at the official
    address reads as public openrouter (`points_at_openrouters_own_api` in
    `providers/llm/openai_compatible.py`)."""
    with TestClient(_app()) as client:
        saved = _put(client, provider="openrouter", api_key="sk-or-secret-Q4dA")

        assert saved.json()["base_url"] == "https://openrouter.ai/api"


def test_the_public_list_provider_still_stores_an_address_it_was_given():
    """A self-hosted gateway registered under that name is stored as is; it should read that
    address, not the public catalog."""
    with TestClient(_app()) as client:
        saved = _put(client, provider="openrouter", base_url="https://gateway.invalid")

        assert saved.json()["base_url"] == "https://gateway.invalid"


def test_a_given_base_url_wins_over_the_official_one():
    """Registering a self-hosted gateway under a name with a known official endpoint. If the
    default overwrote the input, the key would go to an address the registrant did not choose."""
    with TestClient(_app()) as client:
        saved = _put(client, provider="openai", base_url="https://gateway.invalid")

        assert saved.json()["base_url"] == "https://gateway.invalid"


def test_put_replaces_the_existing_key():
    with TestClient(_app()) as client:
        _put(client)
        replaced = _put(client, api_key="sk-ant-rotated-x9Zq")

        assert replaced.status_code == 200
        assert replaced.json()["key_hint"] == "x9Zq"

        # Saving the same provider twice does not add a row.
        assert _providers(client).count("anthropic") == 1


def test_a_rejected_key_is_not_stored():
    def reject(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "invalid key"})

    with TestClient(_app(handler=reject)) as client:
        response = _put(client)

        assert response.status_code == 422
        assert response.json()["code"] == "api_key_rejected"
        assert "anthropic" not in _providers(client)


def test_an_unreachable_provider_is_a_bad_gateway_and_nothing_is_stored():
    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connect timeout")

    with TestClient(_app(handler=unreachable)) as client:
        response = _put(client)

        assert response.status_code == 502
        assert response.json()["code"] == "provider_unavailable"
        assert "anthropic" not in _providers(client)


PRIVATE_BASE_URLS = [
    "http://127.0.0.1",
    "http://169.254.169.254",
    "http://10.0.0.1",
    "http://[::1]:8000",
    "http://[fec0::1]",
    "http://224.0.0.1",
    # A name that resolves to loopback: the text alone does not show it is private.
    "http://localhost:8000",
]


@pytest.mark.parametrize("base_url", PRIVATE_BASE_URLS)
def test_a_private_base_url_is_refused_before_the_provider_is_called(base_url):
    called = []

    def record(request: httpx.Request) -> httpx.Response:
        called.append(request.url)
        return httpx.Response(200, json={"data": []})

    with TestClient(_app(handler=record)) as client:
        refused = _put(client, provider="litellm", base_url=base_url)

        assert refused.status_code == 422, refused.text
        assert refused.json()["message"] == PRIVATE_BASE_URL
        assert refused.json()["code"] == "private_base_url"
        assert called == []
        assert "litellm" not in _providers(client)


@pytest.mark.parametrize(
    "base_url",
    [
        "http://[::1",
        "http://",
        "https://llm.example.com:abc",
        # Hosts httpx accepts that are no host name: an empty label and one over 63 characters.
        "http://a..com",
        f"http://{'a' * 64}.com",
    ],
)
def test_a_base_url_with_no_readable_host_is_refused(base_url):
    with TestClient(_app()) as client:
        refused = _put(client, provider="litellm", base_url=base_url)

        assert refused.status_code == 422, refused.text
        assert refused.json()["message"] == INVALID_BASE_URL
        assert refused.json()["code"] == "invalid_base_url"
        assert "litellm" not in _providers(client)


def test_a_unicode_name_is_resolved_as_the_name_the_request_calls(monkeypatch):
    """httpx calls a Unicode name by its IDNA form, so the check resolves that name."""
    monkeypatch.setitem(RESOLVED, "xn--strae-oqa.de", "10.0.0.9")
    with TestClient(_app()) as client:
        refused = _put(client, provider="litellm", base_url="http://straße.de")

    assert refused.status_code == 422, refused.text


def test_a_trailing_dot_name_is_resolved_as_written():
    """The check request calls the name with its trailing dot. Even though `gw.internal` resolves
    to a private address, the check resolves the dotted name (public, as it is not in the table)."""
    with TestClient(_app()) as client:
        saved = _put(client, provider="litellm", base_url="https://gw.internal.")

    assert saved.status_code == 200, saved.text


def test_an_allowed_name_does_not_open_its_trailing_dot_twin(monkeypatch):
    """A name with and without its trailing dot can resolve differently, so matching is exact."""
    monkeypatch.setenv("ALLOWED_PRIVATE_LLM_HOSTS", "gw.internal")
    monkeypatch.setitem(RESOLVED, "gw.internal.", "10.0.0.9")
    get_settings.cache_clear()

    with TestClient(_app()) as client:
        refused = _put(client, provider="litellm", base_url="http://gw.internal.:4000")

    assert refused.status_code == 422, refused.text


@pytest.mark.parametrize("allowed", ["10.0.0.5", "10.0.0.0/24", "gw.internal"])
def test_a_private_host_the_operator_allows_registers(monkeypatch, allowed):
    monkeypatch.setenv("ALLOWED_PRIVATE_LLM_HOSTS", f"llm.internal, {allowed}")
    get_settings.cache_clear()

    with TestClient(_app()) as client:
        address = "gw.internal" if allowed == "gw.internal" else "10.0.0.5"
        saved = _put(client, provider="litellm", base_url=f"http://{address}:4000")
        other = _put(client, provider="other", base_url="http://10.0.1.5:4000")

    assert saved.status_code == 200, saved.text
    assert saved.json()["base_url"] == f"http://{address}:4000"
    assert other.status_code == 422


def test_delete_removes_the_key():
    with TestClient(_app()) as client:
        _put(client)
        deleted = client.delete("/api/me/api-keys/anthropic")

        assert deleted.status_code == 204
        assert "anthropic" not in _providers(client)


def test_delete_of_a_missing_key_is_not_found():
    with TestClient(_app()) as client:
        response = client.delete("/api/me/api-keys/openai")

    assert response.status_code == 404


def test_a_custom_provider_is_accepted_with_a_base_url():
    """provider is not a fixed list; users extend it by entering new values."""
    with TestClient(_app()) as client:
        response = _put(client, provider="example-proxy", base_url="https://llm-proxy.example.com")

        assert response.status_code == 200
        assert response.json()["provider"] == "example-proxy"


def test_a_custom_provider_requires_a_base_url():
    """A name without a known official endpoint leaves nowhere to validate and nowhere for the
    runtime to call."""
    with TestClient(_app()) as client:
        response = _put(client, provider="example-proxy")

        assert response.status_code == 422
        assert "example-proxy" not in _providers(client)


def test_a_malformed_provider_name_is_rejected_by_the_schema():
    with TestClient(_app()) as client:
        response = _put(client, provider="My Proxy!")

    assert response.status_code == 422


def test_api_keys_require_sign_in_outside_ephemeral_envs(monkeypatch):
    """local and demo (sqlite) pass as the demo user, so point at a real DB to see the rejection.
    The request is cut off with 401 before it uses a session, so it never reaches the DB."""
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://studio:pw@10.0.0.1:5432/studio_dev")
    get_settings.cache_clear()

    with TestClient(_app()) as client:
        response = client.get("/api/me/api-keys")

    assert response.status_code == 401
    assert response.json()["code"] == "sign_in_required"


def _routes(statuses: dict[str, int], seen: list[tuple[str, str, str | None]]):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"data": []})
        auth = request.headers.get("authorization")
        seen.append((request.url.path, request.content.decode(), auth))
        return httpx.Response(statuses.get(request.url.path, 404))

    return handler


@pytest.mark.parametrize(
    ("runtime", "path", "status", "verdict"),
    [
        ("claude", "/v1/messages", 400, "ok"),
        ("codex", "/v1/responses", 422, "ok"),
        ("claude", "/v1/messages", 404, "missing"),
        ("codex", "/v1/responses", 405, "missing"),
        ("claude", "/v1/messages", 401, "unknown"),
        ("codex", "/v1/responses", 503, "unknown"),
    ],
)
def test_check_sends_an_empty_body_to_the_runtime_route_and_reads_the_status(
    runtime, path, status, verdict
):
    """With a route, the empty-body check ends in 4xx without calling a model; without one, 404 or
    405."""
    seen: list[tuple[str, str, str | None]] = []
    with TestClient(_app(_routes({path: status}, seen))) as client:
        stored = _put(client, "litellm", base_url="https://litellm.internal.example.com")
        assert stored.status_code == 200

        response = client.post("/api/me/api-keys/litellm/check", json={"runtime": runtime})

    assert response.status_code == 200
    assert response.json() == {"status": verdict}
    assert seen == [(path, "{}", "Bearer sk-ant-secret-Q4dA")]


def test_check_of_an_unreachable_provider_is_unknown():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"data": []})
        raise httpx.ConnectError("refused")

    with TestClient(_app(handler)) as client:
        _put(client, "litellm", base_url="https://litellm.internal.example.com")

        response = client.post("/api/me/api-keys/litellm/check", json={"runtime": "claude"})

    assert response.json() == {"status": "unknown"}


def test_check_releases_the_connection_before_reaching_the_provider():
    """Holding the connection while waiting on the provider after reading the stored key would let
    one slow provider block the pod's other DB requests."""
    checked_out = []
    pool = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"data": []})
        checked_out.append(pool["engine"].checkedout())
        return httpx.Response(400)

    app = _app(handler)
    with TestClient(app) as client:
        pool["engine"] = app.state.engine.pool
        stored = _put(client, "litellm", base_url="https://litellm.internal.example.com")
        assert stored.status_code == 200

        response = client.post("/api/me/api-keys/litellm/check", json={"runtime": "claude"})

    assert response.status_code == 200
    assert checked_out and set(checked_out) == {0}


def test_check_of_an_unregistered_provider_is_404():
    with TestClient(_app()) as client:
        response = client.post("/api/me/api-keys/nobody/check", json={"runtime": "claude"})

    assert response.status_code == 404


def _counting(calls: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json={"data": []})

    return handler


def test_a_new_provider_needs_its_key():
    with TestClient(_app()) as client:
        response = client.put("/api/me/api-keys/litellm", json={"base_url": "https://gw.invalid"})

        assert response.status_code == 422
        assert "litellm" not in _providers(client)


def test_renaming_alone_moves_the_key_without_calling_the_provider():
    calls: list[str] = []
    with TestClient(_app(_counting(calls))) as client:
        _put(client, "litellm", base_url="https://gw.invalid")
        calls.clear()

        renamed = _put(
            client, "litellm", api_key=None, base_url="https://gw.invalid", rename_to="example-gw"
        )

        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["provider"] == "example-gw"
        assert renamed.json()["key_hint"] == "Q4dA"
        assert renamed.json()["in_use"] == []
        assert "litellm" not in _providers(client)
        assert "example-gw" in _providers(client)

    assert calls == []


def test_an_empty_key_with_a_new_address_checks_the_stored_key_there():
    seen: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers.get("authorization")))
        return httpx.Response(200, json={"data": []})

    with TestClient(_app(handler)) as client:
        _put(client, "litellm", base_url="https://gw.invalid")
        seen.clear()

        moved = _put(client, "litellm", api_key=None, base_url="https://gw2.invalid")

    assert moved.status_code == 200, moved.text
    assert moved.json()["base_url"] == "https://gw2.invalid"
    assert seen and seen[0][0].startswith("https://gw2.invalid")
    assert seen[0][1] == "Bearer sk-ant-secret-Q4dA"


def test_renaming_onto_a_registered_name_is_refused():
    with TestClient(_app()) as client:
        _put(client, "litellm", base_url="https://gw.invalid")
        _put(client, "upstage", base_url="https://up.invalid")

        refused = _put(client, "litellm", api_key=None, rename_to="upstage")

        assert refused.status_code == 409
        assert refused.json()["code"] == "provider_taken"
        assert {"litellm", "upstage"} <= set(_providers(client))


def test_renaming_a_provider_with_no_key_is_not_found():
    with TestClient(_app()) as client:
        response = _put(client, "nothing-here", rename_to="still-nothing")

    assert response.status_code == 404


def test_the_issuing_account_stays_unless_the_form_sends_it():
    """The value sent as `enduser.id` in Claude Code telemetry. Requests that send no key and
    leave the field out (renaming or changing the address only) keep the stored value."""
    with TestClient(_app()) as client:
        saved = _put(client, account_email="issuer@example.com")
        assert saved.status_code == 200, saved.text
        assert saved.json()["account_email"] == "issuer@example.com"

        kept = client.put(
            "/api/me/api-keys/anthropic", json={"base_url": "https://api.anthropic.com"}
        )
        assert kept.status_code == 200, kept.text
        assert kept.json()["account_email"] == "issuer@example.com"

        # Rename only, sending the stored address as is so no provider validation runs.
        renamed = client.put(
            "/api/me/api-keys/anthropic",
            json={"rename_to": "anthropic-old", "base_url": "https://api.anthropic.com"},
        )
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["account_email"] == "issuer@example.com"


@pytest.mark.parametrize(
    "body",
    [
        {"api_key": "sk-ant-secret-Q4dA"},
        {"api_key": "sk-ant-secret-Q4dA", "base_url": "https://gateway.invalid"},
        {"api_key": "sk-ant-secret-Q4dA", "account_email": None},
    ],
)
def test_a_new_anthropic_key_without_its_issuing_account_is_refused(body):
    """An empty email attributes Claude Code costs to nobody, whatever the Base URL."""
    calls: list[str] = []
    with TestClient(_app(_counting(calls))) as client:
        refused = client.put("/api/me/api-keys/anthropic", json=body)

        assert refused.status_code == 422
        assert "anthropic" not in _providers(client)
    assert calls == []


def test_replacing_an_anthropic_key_needs_its_issuing_account_again():
    """Switching to a key issued by another account keeps its costs off the previous account."""
    with TestClient(_app()) as client:
        _put(client, account_email="issuer@example.com")

        refused = client.put("/api/me/api-keys/anthropic", json={"api_key": "sk-ant-other-x9Zq"})

        assert refused.status_code == 422
        stored = next(
            k for k in client.get("/api/me/api-keys").json() if k["provider"] == "anthropic"
        )
        assert stored["key_hint"] == "Q4dA" and stored["account_email"] == "issuer@example.com"


def test_clearing_an_anthropic_keys_issuing_account_is_refused():
    with TestClient(_app()) as client:
        _put(client, account_email="issuer@example.com")

        refused = client.put("/api/me/api-keys/anthropic", json={"account_email": None})

        assert refused.status_code == 422
        stored = next(
            k for k in client.get("/api/me/api-keys").json() if k["provider"] == "anthropic"
        )
        assert stored["account_email"] == "issuer@example.com"


def test_renaming_another_key_to_anthropic_needs_its_issuing_account():
    with TestClient(_app()) as client:
        _put(client, "litellm", base_url="https://api.anthropic.com")

        refused = client.put("/api/me/api-keys/litellm", json={"rename_to": "anthropic"})
        assert refused.status_code == 422
        assert "anthropic" not in _providers(client)

        moved = client.put(
            "/api/me/api-keys/litellm",
            json={"rename_to": "anthropic", "account_email": "issuer@example.com"},
        )
        assert moved.status_code == 200, moved.text
        assert moved.json()["account_email"] == "issuer@example.com"


def test_other_providers_register_without_an_issuing_account():
    with TestClient(_app()) as client:
        saved = _put(client, provider="openai", api_key="sk-openai-Q4dA")

        assert saved.status_code == 200, saved.text
        assert saved.json()["account_email"] is None


def test_an_issuing_account_with_a_separator_is_refused():
    with TestClient(_app()) as client:
        assert _put(client, account_email="a@b,team=x").status_code == 422
