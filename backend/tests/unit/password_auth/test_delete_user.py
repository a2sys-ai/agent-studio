from sqlalchemy import func, select

from studio.database.tables import ApiKey, ApiToken, DeletedAccount, Experiment
from studio.password_auth.tables import PasswordCredential

from .helpers import EMAIL, login, new_client, run_on_database

NEW_USER = {"email": "new@example.com", "name": "New", "password": "new user passphrase"}


def _admin_creates_the_user(admin) -> None:
    assert login(admin).status_code == 200
    assert admin.post("/api/users", json=NEW_USER).status_code == 201


def _count(table, **where) -> int:
    def count(session):
        query = select(func.count()).select_from(table)
        for name, value in where.items():
            query = query.where(getattr(table, name) == value)
        return session.scalar(query)

    return run_on_database(count)


def test_deleting_a_user_signs_them_out_and_removes_their_password_keys_and_tokens(
    initial_admin,
):
    with new_client() as admin, new_client() as user:
        _admin_creates_the_user(admin)
        login(user, NEW_USER["password"], NEW_USER["email"])
        token = user.post("/api/me/api-tokens", json={"name": "ci", "expires_in_days": 30}).json()[
            "token"
        ]
        mine = admin.post("/api/me/api-tokens", json={"name": "ci", "expires_in_days": 30})

        deleted = admin.delete(f"/api/users/{NEW_USER['email']}")
        session_after = user.get("/api/auth/me")
        token_after = user.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    with new_client() as client:
        password_after = login(client, NEW_USER["password"], NEW_USER["email"])

    assert deleted.status_code == 204
    assert session_after.status_code == 401
    assert session_after.json()["code"] == "sign_in_required"
    assert token_after.status_code == 401
    assert password_after.status_code == 401
    assert mine.status_code == 201
    assert _count(ApiToken, user_email=NEW_USER["email"]) == 0
    assert _count(ApiToken, user_email=EMAIL) == 1
    assert _count(PasswordCredential) == 1
    assert _count(DeletedAccount, email=NEW_USER["email"]) == 1


def test_an_admin_api_token_cannot_delete_a_user(initial_admin):
    with new_client() as admin:
        _admin_creates_the_user(admin)
        token = admin.post("/api/me/api-tokens", json={"name": "ci", "expires_in_days": 30}).json()[
            "token"
        ]
    with new_client() as client:
        refused = client.delete(
            f"/api/users/{NEW_USER['email']}", headers={"Authorization": f"Bearer {token}"}
        )

    # Every DELETE through an API token is refused before it reaches the service.
    assert refused.status_code == 403
    assert _count(DeletedAccount, email=NEW_USER["email"]) == 0
    with new_client() as client:
        assert login(client, NEW_USER["password"], NEW_USER["email"]).status_code == 200


def test_deleting_a_user_removes_their_api_keys_only(initial_admin):
    with new_client() as admin:
        _admin_creates_the_user(admin)

    async def add_keys(session):
        for email in (NEW_USER["email"], EMAIL):
            session.add(
                ApiKey(user_email=email, provider="openai", key_ciphertext="x", key_hint="1234")
            )

    run_on_database(add_keys)
    with new_client() as admin:
        login(admin)
        assert admin.delete(f"/api/users/{NEW_USER['email']}").status_code == 204

    assert _count(ApiKey, user_email=NEW_USER["email"]) == 0
    assert _count(ApiKey, user_email=EMAIL) == 1


def test_an_account_made_again_with_the_same_email_owns_its_old_experiments_again(
    initial_admin,
):
    """Experiments refer to their owner by email, so deleting the account leaves them in place
    and a new account with that email can edit them again. Sessions from before the deletion
    stay signed out."""
    with new_client() as admin, new_client() as old_session:
        _admin_creates_the_user(admin)
        login(old_session, NEW_USER["password"], NEW_USER["email"])
        made = old_session.post("/api/experiments", json={"name": "kept"}).json()
        url = f"/api/experiments/{made['id']}"
        old_session.patch(url, json={"visibility": "private"})
        admin.delete(f"/api/users/{NEW_USER['email']}")
        seen_by_admin = admin.get(url).json()

        with new_client() as again:
            signed_up = again.post("/api/auth/password/signup", json=NEW_USER)
            seen_again = again.get(url).json()
        old_after = old_session.get("/api/auth/me")

    assert seen_by_admin["owner_email"] == NEW_USER["email"]
    assert signed_up.status_code == 201
    assert {"edit", "delete", "transfer"} <= set(seen_again["can"])
    assert old_after.status_code == 401
    assert _count(Experiment, owner=NEW_USER["email"]) == 1
