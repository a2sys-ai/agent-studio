import base64
import json
from datetime import datetime, timedelta

import pytest
from itsdangerous import TimestampSigner
from sqlalchemy import delete, func, select

from studio.database.tables import User
from studio.password_auth.bootstrap import InitialAdminError, apply_initial_admin
from studio.password_auth.hashing import hash_password
from studio.password_auth.tables import PasswordCredential, PasswordLoginAttempt

from .helpers import EMAIL, OTHER_PASSWORD, PASSWORD, login, new_client, run_on_database


def _counts(session):
    async def count():
        users = await session.scalar(
            select(func.count()).select_from(User).where(User.email == EMAIL)
        )
        credentials = await session.scalar(select(func.count()).select_from(PasswordCredential))
        return users, credentials

    return count()


def test_running_the_hook_twice_leaves_one_account(initial_admin):
    with new_client() as client:
        client.portal.call(apply_initial_admin, client.app)

    assert run_on_database(_counts) == (1, 1)


def test_a_restart_with_the_same_value_keeps_the_password_changed_since(initial_admin):
    async def change_password(session):
        credential = await session.scalar(select(PasswordCredential))
        credential.password_hash = await hash_password(OTHER_PASSWORD)

    with new_client():
        pass
    run_on_database(change_password)
    with new_client() as client:
        assert login(client, password=OTHER_PASSWORD).status_code == 200
        assert login(client, password=PASSWORD).status_code == 401


def test_a_changed_value_applies_the_new_password_and_ends_old_sessions(initial_admin):
    with new_client() as first:
        login(first)
        old_cookies = dict(first.cookies)

    initial_admin(OTHER_PASSWORD)
    with new_client() as client:
        for name, value in old_cookies.items():
            client.cookies.set(name, value)
        assert client.get("/api/auth/me").status_code == 401
        assert login(client, password=OTHER_PASSWORD).status_code == 200
        assert login(client, password=PASSWORD).status_code == 401


def test_a_changed_value_deletes_the_accounts_api_tokens(initial_admin):
    with new_client() as first:
        login(first)
        token = first.post("/api/me/api-tokens", json={"name": "cli", "expires_in_days": 90})
        headers = {"Authorization": f"Bearer {token.json()['token']}"}
        assert first.get("/api/auth/me", headers=headers).status_code == 200

    initial_admin(OTHER_PASSWORD)
    with new_client() as client:
        assert client.get("/api/auth/me", headers=headers).status_code == 401


def test_a_changed_value_unlocks_the_account_and_restores_admin(initial_admin):
    async def damage(session):
        user = await session.scalar(select(User).where(User.email == EMAIL))
        user.role = user.role.MEMBER
        session.add(
            PasswordLoginAttempt(
                email=EMAIL,
                failed_count=5,
                window_start=datetime(2999, 1, 1),
                locked_until=datetime(2999, 1, 1),
            )
        )

    with new_client():
        pass
    run_on_database(damage)
    initial_admin(OTHER_PASSWORD)
    with new_client() as client:
        assert login(client, password=OTHER_PASSWORD).status_code == 200
        assert client.get("/api/auth/me").json()["role"] == "admin"


def test_an_email_that_belongs_to_a_google_account_stops_the_server(initial_admin):
    async def add_google_user(session):
        session.add(User(email=EMAIL, name="G", sign_in_method="google", account_id="1"))

    with new_client():
        pass
    run_on_database(_delete_admin)
    run_on_database(add_google_user)

    with (
        pytest.raises(InitialAdminError, match="already belongs to a google account"),
        new_client(),
    ):
        pass


async def _delete_admin(session):
    user = await session.scalar(select(User).where(User.email == EMAIL))
    await session.delete(user)


def test_only_one_of_the_two_values_stops_the_server(monkeypatch):
    monkeypatch.setenv("INITIAL_ADMIN_EMAIL", EMAIL)

    with pytest.raises(InitialAdminError, match="must be set together"), new_client():
        pass


def test_a_short_password_stops_the_server(initial_admin):
    initial_admin("too short")

    with pytest.raises(InitialAdminError, match="at least 12 characters"), new_client():
        pass


def test_the_account_row_blocks_a_google_sign_in_with_the_same_email(initial_admin):
    with new_client():
        pass

    async def read(session):
        return await session.scalar(select(User).where(User.email == EMAIL))

    user = run_on_database(read)
    assert (user.sign_in_method, user.account_id) == ("password", str(user.id))


def test_creating_the_admin_clears_a_lock_made_before_the_account_existed(initial_admin):
    async def lock_without_account(session):
        await session.execute(delete(PasswordCredential))
        await session.execute(delete(User).where(User.email == EMAIL))
        session.add(
            PasswordLoginAttempt(
                email=EMAIL,
                failed_count=5,
                window_start=datetime(2999, 1, 1),
                locked_until=datetime(2999, 1, 1),
            )
        )

    with new_client():
        pass
    run_on_database(lock_without_account)
    with new_client() as client:
        assert login(client).status_code == 200


@pytest.mark.parametrize(
    "email",
    [
        "admin",
        "@example.com",
        "admin@",
        "a@b@example.com",
        "admin @example.com",
        "admin@ example.com",
        "a" * 320 + "@x.io",
    ],
)
def test_a_value_that_is_not_an_email_stops_the_server(initial_admin, email):
    initial_admin(email=email)

    with pytest.raises(InitialAdminError, match="is not an email address"), new_client():
        pass


def test_a_long_local_part_is_cut_to_fit_the_name_column(initial_admin):
    email = "a" * 250 + "@example.com"
    initial_admin(email=email)

    with new_client():
        pass

    async def read(session):
        return await session.scalar(select(User).where(User.email == email))

    assert len(run_on_database(read).name) == 200


def test_a_cookie_from_before_the_account_existed_is_refused(initial_admin):
    async def created_at(session):
        user = await session.scalar(select(User).where(User.email == EMAIL))
        return user.sessions_valid_after

    with new_client() as client:
        valid_after = run_on_database(created_at)
        assert valid_after is not None
        stale = {
            "email": EMAIL,
            "name": "admin",
            "picture_url": None,
            "role": "admin",
            "signed_in_with": "google",
            "signed_in_at": (valid_after - timedelta(days=1)).isoformat(),
        }
        data = base64.b64encode(json.dumps({"user": stale}).encode())
        client.cookies.set("session", TimestampSigner("s" * 32).sign(data).decode())

        assert client.get("/api/auth/me").status_code == 401
