import asyncio

import pytest
from sqlalchemy import select

from api.workflow_helpers import MEMBER, OTHER, VIEWER, register, signed_in
from studio.core.config import get_settings
from studio.database.tables import ApiKey, ApiToken, User


@pytest.fixture(autouse=True)
def _local(monkeypatch):
    for name in ("DATABASE_URL", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "PUBLIC_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setenv("SESSION_SECRET", "s" * 32)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def client():
    client = signed_in(MEMBER)
    yield client
    client.__exit__(None, None, None)


def _person(index: int) -> dict:
    return {**MEMBER, "email": f"tester{index:02}@example.com", "name": f"Tester {index:02}"}


def test_search_matches_part_of_the_name_or_the_email_whatever_the_case(client):
    register(client.app, {**OTHER, "name": "Other Person"}, {**VIEWER, "email": "view@example.com"})

    by_name = client.get("/api/users/search", params={"q": "PERS"}).json()
    by_email = client.get("/api/users/search", params={"q": "view@"}).json()

    assert by_name == {
        "items": [{"email": "other@example.com", "name": "Other Person", "role": "member"}],
        "total": 1,
    }
    assert by_email["items"][0]["role"] == "viewer"


def test_search_returns_eight_people_and_the_number_that_matched(client):
    register(client.app, *[_person(index) for index in range(11)])

    found = client.get("/api/users/search", params={"q": "tester"}).json()

    assert [row["email"] for row in found["items"]] == [
        f"tester{index:02}@example.com" for index in range(8)
    ]
    assert found["total"] == 11


def test_search_treats_a_wildcard_as_the_character_it_is(client):
    register(client.app, OTHER)

    assert client.get("/api/users/search", params={"q": "%%"}).json()["total"] == 0


def test_search_needs_two_characters(client):
    assert client.get("/api/users/search", params={"q": "a"}).status_code == 422


ADMIN = {**MEMBER, "email": "admin@example.com", "name": "Admin", "role": "admin"}


@pytest.fixture
def admin():
    client = signed_in(ADMIN)
    register(client.app, ADMIN, OTHER)
    yield client
    client.__exit__(None, None, None)


def _by_email(rows: list[dict]) -> dict[str, dict]:
    return {row["email"]: row for row in rows}


def test_only_an_admin_lists_users(admin):
    register(admin.app, VIEWER)

    seen_by_admin = _by_email(admin.get("/api/users").json())
    by_member = signed_in(OTHER, admin.app).get("/api/users")
    by_viewer = signed_in(VIEWER, admin.app).get("/api/users")

    assert seen_by_admin["other@example.com"] == {
        "email": "other@example.com",
        "name": "User",
        "role": "member",
        "sign_in_method": "google",
        "account_name": None,
        "last_login_at": None,
        "cluster": None,
    }
    assert (by_member.status_code, by_viewer.status_code) == (403, 403)
    assert "Admin" in by_member.json()["message"]


def test_a_viewer_still_searches_users(admin):
    register(admin.app, VIEWER)

    found = signed_in(VIEWER, admin.app).get("/api/users/search", params={"q": "ad"})

    assert found.status_code == 200
    assert found.json()["items"][0]["email"] == "admin@example.com"


def test_an_admin_changes_a_role(admin):
    promoted = admin.patch("/api/users/Other@Example.com", json={"role": "admin"})

    assert promoted.json()["role"] == "admin" and "dataset_admin" not in promoted.json()


def test_the_last_admin_keeps_the_role_until_another_admin_exists(admin):
    refused = admin.patch("/api/users/admin@example.com", json={"role": "member"})
    admin.patch("/api/users/other@example.com", json={"role": "admin"})
    allowed = admin.patch("/api/users/admin@example.com", json={"role": "member"})

    assert refused.status_code == 409
    assert "The last Admin" in refused.text
    assert allowed.json()["role"] == "member"


def test_only_an_admin_changes_users_and_the_old_owner_value_is_not_taken(admin):
    member = signed_in(OTHER, admin.app)

    assert member.patch("/api/users/admin@example.com", json={"role": "viewer"}).status_code == 403
    assert admin.patch("/api/users/other@example.com", json={"role": "owner"}).status_code == 422
    assert admin.patch("/api/users/nobody@example.com", json={"role": "viewer"}).status_code == 404


@pytest.mark.parametrize("q", ["  ", " t ", "t   "])
def test_search_does_not_count_the_spaces_around_the_words(client, q):
    register(client.app, _person(0))

    assert client.get("/api/users/search", params={"q": q}).json() == {"items": [], "total": 0}


def _cluster_of(client, email: str) -> str | None:
    async def read() -> str | None:
        async with client.app.state.session_factory() as session:
            return await session.scalar(select(User.cluster).where(User.email == email))

    return asyncio.run(read())


@pytest.fixture
def two_clusters(monkeypatch):
    monkeypatch.setenv(
        "EXECUTION_CLUSTERS",
        '[{"name": "agent-studio-prod", "endpoint": "e", "max_workflow_runs": 1, '
        '"harbor_gke_project": "p", "harbor_gke_region": "r", "harbor_gke_cluster": "c", '
        '"max_total_concurrent_trials": 1}]',
    )
    get_settings.cache_clear()


def test_an_admin_sets_a_users_cluster(admin, two_clusters):
    done = admin.patch("/api/users/other@example.com", json={"cluster": "agent-studio-prod"})

    assert done.status_code == 200 and done.json()["cluster"] == "agent-studio-prod"
    assert _cluster_of(admin, "other@example.com") == "agent-studio-prod"


def test_an_unknown_cluster_is_refused(admin, two_clusters):
    refused = admin.patch("/api/users/other@example.com", json={"cluster": "gone"})

    assert refused.status_code == 422
    assert refused.json()["code"] == "unknown_cluster_choice"
    assert _cluster_of(admin, "other@example.com") is None


def test_in_cluster_is_accepted_by_name(admin):
    done = admin.patch("/api/users/other@example.com", json={"cluster": "in-cluster"})

    assert done.json()["cluster"] == "in-cluster"


def test_null_clears_the_cluster(admin, two_clusters):
    admin.patch("/api/users/other@example.com", json={"cluster": "agent-studio-prod"})

    cleared = admin.patch("/api/users/other@example.com", json={"cluster": None})

    assert cleared.json()["cluster"] is None
    assert _cluster_of(admin, "other@example.com") is None


def test_a_patch_without_cluster_leaves_it(admin, two_clusters):
    admin.patch("/api/users/other@example.com", json={"cluster": "agent-studio-prod"})

    admin.patch("/api/users/other@example.com", json={"role": "viewer"})

    assert _cluster_of(admin, "other@example.com") == "agent-studio-prod"


def test_a_member_cannot_set_a_cluster(admin, two_clusters):
    member = signed_in(OTHER, admin.app)

    refused = member.patch("/api/users/other@example.com", json={"cluster": "agent-studio-prod"})

    assert refused.status_code == 403
    assert _cluster_of(admin, "other@example.com") is None


def _add_sign_ins(client, *rows: tuple[str, str, str | None]) -> None:
    async def add() -> None:
        async with client.app.state.session_factory() as session:
            for email, method, account_name in rows:
                account_id = email.split("@")[0]
                session.add(
                    User(
                        email=email,
                        name=email,
                        sign_in_method=method,
                        account_id=account_id,
                        account_name=account_name,
                    )
                )
            await session.commit()

    asyncio.run(add())


def test_anyone_signed_in_reads_the_github_logins_by_email(client):
    _add_sign_ins(
        client,
        ("298545363@users.noreply.github.com", "github", "octocat"),
        ("1@users.noreply.github.com", "github", None),
        ("google@example.com", "google", None),
    )
    register(client.app, VIEWER)

    by_member = client.get("/api/users/account-names")
    by_viewer = signed_in(VIEWER, client.app).get("/api/users/account-names")

    assert by_member.json() == [
        {"email": "298545363@users.noreply.github.com", "account_name": "octocat"}
    ]
    assert by_viewer.json() == by_member.json()


def test_an_admin_deletes_a_user_and_the_list_no_longer_has_them(admin):
    deleted = admin.delete("/api/users/Other@Example.com")

    assert deleted.status_code == 204
    assert "other@example.com" not in _by_email(admin.get("/api/users").json())


def test_only_an_admin_deletes_users(admin):
    register(admin.app, VIEWER)

    by_member = signed_in(OTHER, admin.app).delete("/api/users/user@example.com")
    by_viewer = signed_in(VIEWER, admin.app).delete("/api/users/other@example.com")

    assert (by_member.status_code, by_viewer.status_code) == (403, 403)
    assert "Only an Admin can delete users" in by_member.json()["message"]
    assert "other@example.com" in _by_email(admin.get("/api/users").json())


def test_an_admin_cannot_delete_themselves(admin):
    refused = admin.delete("/api/users/admin@example.com")

    assert refused.status_code == 409
    assert refused.json()["code"] == "cannot_delete_yourself"


def test_the_last_admin_cannot_be_deleted(admin):
    # An admin cookie whose account has no users row, so admin@example.com is the only admin row.
    outsider = signed_in({**ADMIN, "email": "outside@example.com"}, admin.app)

    refused = outsider.delete("/api/users/admin@example.com")
    admin.patch("/api/users/other@example.com", json={"role": "admin"})
    allowed = outsider.delete("/api/users/admin@example.com")

    assert refused.status_code == 409
    assert refused.json()["code"] == "cannot_delete_last_admin"
    assert allowed.status_code == 204


def test_deleting_an_unknown_user_is_a_404(admin):
    missing = admin.delete("/api/users/nobody@example.com")

    assert missing.status_code == 404
    assert missing.json()["code"] == "no_such_user"


def _rows_of(client, table, email: str) -> int:
    async def count() -> int:
        async with client.app.state.session_factory() as session:
            rows = await session.scalars(select(table).where(table.user_email == email))
            return len(list(rows))

    return asyncio.run(count())


def test_deleting_a_user_keeps_other_users_keys_and_tokens(admin):
    async def add() -> None:
        from datetime import datetime

        async with admin.app.state.session_factory() as session:
            for index, email in enumerate(("other@example.com", "admin@example.com")):
                session.add(
                    ApiKey(user_email=email, provider="openai", key_ciphertext="x", key_hint="1")
                )
                session.add(
                    ApiToken(
                        user_email=email,
                        name="t",
                        token_hash=str(index) * 64,
                        hint="1",
                        expires_at=datetime(2099, 1, 1),
                    )
                )
            await session.commit()

    asyncio.run(add())

    admin.delete("/api/users/other@example.com")

    assert _rows_of(admin, ApiKey, "other@example.com") == 0
    assert _rows_of(admin, ApiToken, "other@example.com") == 0
    assert _rows_of(admin, ApiKey, "admin@example.com") == 1
    assert _rows_of(admin, ApiToken, "admin@example.com") == 1


def test_a_deleted_users_session_is_signed_out(admin):
    other = signed_in(OTHER, admin.app)
    assert other.get("/api/auth/me").status_code == 200

    admin.delete("/api/users/other@example.com")

    assert other.get("/api/auth/me").status_code == 401
