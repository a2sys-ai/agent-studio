import asyncio
from datetime import timedelta

import pytest
from sqlalchemy import update

from studio.database.base import naive_utcnow
from studio.database.tables import ApiToken
from studio.services import api_tokens

from .workflow_helpers import MEMBER, OTHER, register, signed_in


@pytest.fixture
def client():
    client = signed_in(MEMBER)
    register(client.app, MEMBER, OTHER)
    yield client
    client.__exit__(None, None, None)


def _create(client, name="laptop-cli", days=90):
    return client.post("/api/me/api-tokens", json={"name": name, "expires_in_days": days})


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _expire(app, name: str) -> None:
    async def run() -> None:
        async with app.state.session_factory() as session:
            await session.execute(
                update(ApiToken)
                .where(ApiToken.name == name)
                .values(expires_at=naive_utcnow() - timedelta(days=1))
            )
            await session.commit()

    asyncio.run(run())


def test_the_token_is_shown_once_and_the_list_keeps_only_its_last_four(client):
    made = _create(client)
    listed = client.get("/api/me/api-tokens").json()

    token = made.json()["token"]
    assert made.status_code == 201 and token.startswith("ast_")
    assert [(row["name"], row["hint"]) for row in listed] == [("laptop-cli", token[-4:])]
    assert "token" not in listed[0] and listed[0]["last_used_at"] is None


def test_a_token_request_is_judged_as_the_person_who_made_it(client):
    token = _create(client).json()["token"]
    anonymous = signed_in(OTHER, client.app)
    anonymous.cookies.clear()

    me = anonymous.get("/api/auth/me", headers=_bearer(token))
    used = client.get("/api/me/api-tokens").json()[0]["last_used_at"]

    assert (me.json()["email"], me.json()["role"]) == (MEMBER["email"], "member")
    assert used is not None


def test_a_token_request_cannot_delete(client):
    made = _create(client).json()

    refused = client.delete(f"/api/me/api-tokens/{made['id']}", headers=_bearer(made["token"]))

    assert refused.status_code == 403


def test_a_token_request_cannot_make_another_token(client):
    made = _create(client).json()

    refused = client.post(
        "/api/me/api-tokens",
        json={"name": "spare", "expires_in_days": 365},
        headers=_bearer(made["token"]),
    )

    assert refused.status_code == 403
    assert api_tokens.TOKEN_CANNOT_CREATE_TOKEN in refused.text
    assert [row["name"] for row in client.get("/api/me/api-tokens").json()] == ["laptop-cli"]


def test_a_wrong_an_expired_and_a_revoked_token_are_refused(client):
    kept, gone = _create(client, "kept").json(), _create(client, "gone").json()
    _expire(client.app, "kept")
    assert client.delete(f"/api/me/api-tokens/{gone['id']}").status_code == 204

    statuses = [
        client.get("/api/auth/me", headers=_bearer(value)).status_code
        for value in ("ast_wrong", kept["token"], gone["token"])
    ]

    assert statuses == [401, 401, 401]


def test_names_are_unique_for_one_person_and_follow_the_pattern(client):
    assert _create(client).status_code == 201
    other = signed_in(OTHER, client.app)

    assert _create(client).status_code == 409
    assert _create(other).status_code == 201
    assert _create(client, "has space").status_code == 422
    assert _create(client, "ok", days=7).status_code == 422


def test_five_live_tokens_are_the_limit_and_an_expired_one_does_not_count(client):
    for index in range(api_tokens.MAX_TOKENS):
        assert _create(client, f"t{index}").status_code == 201

    full = _create(client, "sixth")
    _expire(client.app, "t0")
    after = _create(client, "sixth")

    assert full.status_code == 422 and "Up to 5 tokens" in full.text
    assert after.status_code == 201
    assert len(client.get("/api/me/api-tokens").json()) == 6


def test_a_person_cannot_revoke_another_persons_token(client):
    made = _create(client).json()
    other = signed_in(OTHER, client.app)

    assert other.delete(f"/api/me/api-tokens/{made['id']}").status_code == 404
