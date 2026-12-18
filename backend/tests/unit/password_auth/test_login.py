import base64
import json
from datetime import UTC, datetime, timedelta

from itsdangerous import TimestampSigner
from sqlalchemy import select

from studio.database.tables import User
from studio.password_auth.tables import PasswordLoginAttempt

from .helpers import EMAIL, WRONG, login, new_client, run_on_database


def test_the_first_admin_signs_in_and_is_an_admin(initial_admin):
    with new_client() as client:
        response = login(client)
        me = client.get("/api/auth/me")

    assert response.status_code == 200
    assert response.json()["email"] == EMAIL
    assert response.json()["signed_in_with"] == "password"
    assert me.status_code == 200
    assert me.json()["role"] == "admin"
    assert me.json()["signed_in_with"] == "password"


def test_logout_ends_the_session(initial_admin):
    with new_client() as client:
        login(client)
        assert client.post("/api/auth/logout").status_code == 204
        assert client.get("/api/auth/me").status_code == 401


def test_signing_in_replaces_what_the_session_held(initial_admin):
    with new_client() as client:
        client.cookies.set("session", "stale")
        assert login(client).status_code == 200
        assert client.get("/api/auth/me").status_code == 200


def test_an_unknown_email_and_a_wrong_password_look_the_same(initial_admin):
    with new_client() as client:
        unknown = login(client, email="nobody@example.com")
        wrong = login(client, password=WRONG)

    assert unknown.status_code == wrong.status_code == 401
    assert unknown.json()["code"] == wrong.json()["code"] == "sign_in_refused"
    assert (
        unknown.json()["message"]
        == wrong.json()["message"]
        == ("The email or password is incorrect. Check them and try again.")
    )


def _without_request_id(response):
    return {k: v for k, v in response.json().items() if k != "request_id"}


def _locked_responses(client, email, password=WRONG):
    return [login(client, email=email, password=password) for _ in range(7)]


async def _move_windows_past_expiry(session):
    for attempt in (await session.scalars(select(PasswordLoginAttempt))).all():
        attempt.window_start -= timedelta(minutes=16)


async def _attempt_emails(session):
    return set((await session.scalars(select(PasswordLoginAttempt.email))).all())


def test_an_unknown_email_is_locked_exactly_like_a_real_account(initial_admin):
    with new_client() as client:
        real = _locked_responses(client, EMAIL)
        unknown = _locked_responses(client, "nobody@example.com")

    assert [r.status_code for r in real] == [r.status_code for r in unknown]
    assert [r.status_code for r in unknown] == [401, 401, 401, 401, 429, 429, 429]
    for before, after in zip(real, unknown, strict=True):
        assert _without_request_id(before) == _without_request_id(after)
        assert (before.headers.get("Retry-After") is None) == (
            after.headers.get("Retry-After") is None
        )


def test_the_sixth_attempt_is_the_same_for_every_kind_of_email(initial_admin):
    async def add_google_user(session):
        session.add(User(email="g@example.com", name="G", sign_in_method="google", account_id="1"))

    with new_client():
        pass
    run_on_database(add_google_user)
    with new_client() as client:
        sixth = {
            email: _locked_responses(client, email)[5]
            for email in (EMAIL, "nobody@example.com", "g@example.com")
        }

    assert {r.status_code for r in sixth.values()} == {429}
    assert len({r.json()["message"] for r in sixth.values()}) == 1
    assert all(1 <= int(r.headers["Retry-After"]) <= 15 * 60 + 1 for r in sixth.values())


def test_the_right_password_is_refused_while_locked_and_the_count_is_by_normalized_email(
    initial_admin,
):
    with new_client() as client:
        for variant in (EMAIL.upper(), f"  {EMAIL}", EMAIL, EMAIL.title(), f"{EMAIL} "):
            login(client, email=variant, password=WRONG)
        assert login(client).status_code == 429


def test_expired_attempt_rows_are_removed_when_a_failure_is_recorded(initial_admin):
    with new_client() as client:
        login(client, email="old1@example.com", password=WRONG)
        login(client, email="old2@example.com", password=WRONG)
        run_on_database(_move_windows_past_expiry)
        login(client, email="fresh@example.com", password=WRONG)

    assert run_on_database(_attempt_emails) == {"fresh@example.com"}


def test_a_lock_that_is_still_running_is_not_removed(initial_admin):
    with new_client() as client:
        _locked_responses(client, "locked@example.com")
        run_on_database(_move_windows_past_expiry)
        login(client, email="other@example.com", password=WRONG)

    assert run_on_database(_attempt_emails) == {"locked@example.com", "other@example.com"}


def test_five_wrong_passwords_lock_the_account_even_for_the_right_one(initial_admin):
    with new_client() as client:
        for _ in range(4):
            assert login(client, password=WRONG).status_code == 401
        fifth = login(client, password=WRONG)
        right = login(client)

    assert fifth.status_code == 429
    assert fifth.headers["Retry-After"] == str(15 * 60)
    assert right.status_code == 429
    assert 1 <= int(right.headers["Retry-After"]) <= 15 * 60
    assert "15 minutes" in right.json()["message"]


def test_a_right_password_resets_the_count(initial_admin):
    with new_client() as client:
        for _ in range(4):
            login(client, password=WRONG)
        assert login(client).status_code == 200
        assert run_on_database(_attempt_emails) == set()
        for _ in range(4):
            assert login(client, password=WRONG).status_code == 401


def test_the_lock_ends_after_fifteen_minutes(initial_admin):
    async def expire(session):
        attempt = await session.scalar(select(PasswordLoginAttempt))
        attempt.window_start -= timedelta(minutes=16)
        attempt.locked_until -= timedelta(minutes=16)

    with new_client() as client:
        for _ in range(5):
            login(client, password=WRONG)
        run_on_database(expire)
        assert login(client).status_code == 200


def test_a_cookie_older_than_sessions_valid_after_is_refused(initial_admin):
    async def reset_sessions(session):
        user = await session.scalar(select(User).where(User.email == EMAIL))
        user.sessions_valid_after = datetime.now(UTC).replace(tzinfo=None) + timedelta(seconds=1)

    with new_client() as client:
        login(client)
        assert client.get("/api/auth/me").status_code == 200
        run_on_database(reset_sessions)
        assert client.get("/api/auth/me").status_code == 401


def test_a_cookie_without_a_sign_in_time_is_refused_once_sessions_were_reset(initial_admin):
    async def reset_sessions(session):
        user = await session.scalar(select(User).where(User.email == EMAIL))
        user.sessions_valid_after = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)

    user = {
        "email": EMAIL,
        "name": "admin",
        "picture_url": None,
        "role": "admin",
        "signed_in_with": "password",
    }
    data = base64.b64encode(json.dumps({"user": user}).encode())
    cookie = TimestampSigner("s" * 32).sign(data).decode()

    with new_client() as client:
        login(client)
        run_on_database(reset_sessions)
        client.cookies.clear()
        client.cookies.set("session", cookie)
        assert client.get("/api/auth/me").status_code == 401


def test_a_token_made_by_a_password_account_says_password(initial_admin):
    with new_client() as client:
        login(client)
        made = client.post("/api/me/api-tokens", json={"name": "cli", "expires_in_days": 90})
        token = made.json()["token"]

    with new_client() as anonymous:
        me = anonymous.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})

    assert me.status_code == 200
    assert me.json()["signed_in_with"] == "password"


def test_an_account_from_another_sign_in_cannot_use_the_password_route(initial_admin):
    async def add_google_user(session):
        session.add(User(email="g@example.com", name="G", sign_in_method="google", account_id="1"))

    with new_client():
        pass
    run_on_database(add_google_user)
    with new_client() as client:
        assert login(client, email="g@example.com").status_code == 401


def test_a_password_over_the_limit_is_refused_before_hashing(initial_admin):
    with new_client() as client:
        assert login(client, password="x" * 129).status_code == 422


def test_an_email_too_long_after_lowercasing_is_refused_like_any_other(initial_admin):
    with new_client() as client:
        response = login(client, email="İ" * 300 + "@example.com", password=WRONG)

    assert response.status_code == 401
    assert response.json()["message"] == (
        "The email or password is incorrect. Check them and try again."
    )
