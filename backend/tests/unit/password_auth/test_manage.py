from fastapi.testclient import TestClient
from sqlalchemy import select

from studio.database.tables import ApiToken, Role, User
from studio.password_auth.tables import PasswordLoginAttempt
from studio.services import api_tokens

from .helpers import (
    EMAIL,
    OTHER_PASSWORD,
    PASSWORD,
    WRONG,
    login,
    new_client,
    run_on_database,
    signed_cookie,
)

NEW_USER = {"email": "new@example.com", "name": "New", "password": "new user passphrase"}
CHANGED = "a changed passphrase"


def _second_browser(client: TestClient) -> TestClient:
    other = new_client()
    other.__enter__()
    other.cookies.update(client.cookies)
    return other


def _fresh_login(password: str, email: str = EMAIL):
    with new_client() as client:
        return login(client, password, email)


def _admin(client: TestClient) -> None:
    assert login(client).status_code == 200


def _create(client: TestClient, **fields):
    return client.post("/api/users", json={**NEW_USER, **fields})


def test_turned_off_there_is_no_create_route_and_no_password_routes(monkeypatch, tmp_path):
    monkeypatch.setenv("PASSWORD_AUTH_ENABLED", "false")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "123-abc.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "GOCSPX-x")

    from studio.main import create_app

    with TestClient(create_app(static_dir=tmp_path)) as client:
        assert client.post("/api/users", json=NEW_USER).status_code == 405
        assert client.get("/api/auth/password").status_code == 404
        assert (
            client.post("/api/auth/password", json={"current_password": "a", "new_password": "b"})
        ).status_code == 404
        assert (
            client.post("/api/users/a@example.com/password", json={"password": "x"})
        ).status_code == 404


def test_a_user_created_without_a_role_is_a_member_and_signs_in(initial_admin):
    with new_client() as admin, new_client() as user:
        _admin(admin)
        created = _create(admin)
        signed_in = login(user, NEW_USER["password"], NEW_USER["email"])

    assert created.status_code == 201
    assert created.json()["role"] == "member"
    assert created.json()["sign_in_method"] == "password"
    assert signed_in.status_code == 200
    assert signed_in.json()["role"] == "member"


def test_a_created_account_cannot_be_taken_over_by_another_method(initial_admin):
    with new_client() as admin:
        _admin(admin)
        _create(admin, role="viewer")

    row = run_on_database(lambda s: s.scalar(select(User).where(User.email == NEW_USER["email"])))
    assert row.sign_in_method == "password"
    assert row.account_id == str(row.id)
    assert row.role is Role.VIEWER


def test_the_same_email_twice_is_a_conflict_whatever_the_case(initial_admin):
    with new_client() as admin:
        _admin(admin)
        assert _create(admin).status_code == 201
        again = _create(admin, email="NEW@example.com ")
        admin_email = _create(admin, email=EMAIL)

    assert again.status_code == admin_email.status_code == 409
    assert again.json()["code"] == admin_email.json()["code"] == "email_taken"


def test_a_created_account_follows_the_password_rules(initial_admin):
    with new_client() as admin:
        _admin(admin)
        short = _create(admin, password="short")
        same_as_email = _create(admin, password=NEW_USER["email"])
        bad_email = _create(admin, email="not an email")
        no_name = _create(admin, name="  ")

    for response, field, code in (
        (short, "password", "password_too_short"),
        (same_as_email, "password", "password_is_email"),
        (bad_email, "email", "email_invalid"),
        (no_name, "name", "name_invalid"),
    ):
        assert response.status_code == 422
        assert response.json()["detail"][0]["loc"] == ["body", field]
        assert response.json()["code"] == response.json()["detail"][0]["type"] == code


def test_create_and_reset_need_an_admin_cookie(initial_admin):
    with new_client() as admin, new_client() as member:
        _admin(admin)
        _create(admin, role="member")
        login(member, NEW_USER["password"], NEW_USER["email"])
        refused = [
            member.post("/api/users", json={**NEW_USER, "email": "x@example.com"}),
            member.post(f"/api/users/{EMAIL}/password", json={"password": CHANGED}),
        ]

    assert [r.status_code for r in refused] == [403, 403]


def test_create_and_reset_refuse_an_api_token_even_an_admins(initial_admin):
    with new_client() as admin:
        _admin(admin)
        _create(admin)

    async def make_token(session):
        from studio.models.access import ApiTokenCreate

        created = await api_tokens.create_token(
            session, EMAIL, ApiTokenCreate(name="t", expires_in_days=30)
        )
        return created.token

    token = run_on_database(make_token)
    headers = {"Authorization": f"Bearer {token}"}
    with new_client() as client:
        create = client.post(
            "/api/users", json={**NEW_USER, "email": "y@example.com"}, headers=headers
        )
        reset = client.post(
            f"/api/users/{NEW_USER['email']}/password", json={"password": CHANGED}, headers=headers
        )

    assert [create.status_code, reset.status_code] == [403, 403]


def test_changing_the_password_ends_other_sessions_and_keeps_this_one(initial_admin):
    with new_client() as client:
        _admin(client)
        other = _second_browser(client)
        changed = client.post(
            "/api/auth/password", json={"current_password": PASSWORD, "new_password": CHANGED}
        )
        this_one = client.get("/api/auth/me")
        other_one = other.get("/api/auth/me")
        new_login = _fresh_login(CHANGED)
        old_login = _fresh_login(PASSWORD)

    assert changed.status_code == 204
    assert this_one.status_code == 200
    assert other_one.status_code == 401
    assert new_login.status_code == 200
    assert old_login.status_code == 401


def test_a_wrong_current_password_is_a_422_on_that_field(initial_admin):
    with new_client() as client:
        _admin(client)
        response = client.post(
            "/api/auth/password", json={"current_password": WRONG, "new_password": CHANGED}
        )
        still = client.get("/api/auth/me")

    assert response.status_code == 422
    assert response.json()["code"] == "wrong_current_password"
    assert response.json()["detail"][0]["loc"] == ["body", "current_password"]
    assert response.json()["detail"][0]["type"] == "wrong_current_password"
    assert response.json()["message"] == (
        "The current password is incorrect. Check it and try again."
    )
    assert still.status_code == 200


def test_a_new_password_that_breaks_the_rules_is_a_422_on_that_field(initial_admin):
    with new_client() as client:
        _admin(client)
        response = client.post(
            "/api/auth/password", json={"current_password": PASSWORD, "new_password": "short"}
        )

    assert response.status_code == 422
    assert response.json()["code"] == "password_too_short"
    assert response.json()["detail"][0]["loc"] == ["body", "new_password"]
    assert response.json()["detail"][0]["type"] == "password_too_short"


def test_wrong_current_passwords_lock_the_account_for_15_minutes(initial_admin):
    with new_client() as client:
        _admin(client)
        body = {"current_password": WRONG, "new_password": CHANGED}
        statuses = [client.post("/api/auth/password", json=body) for _ in range(5)]
        right = client.post(
            "/api/auth/password", json={"current_password": PASSWORD, "new_password": CHANGED}
        )

    assert [r.status_code for r in statuses] == [422, 422, 422, 422, 429]
    assert statuses[4].headers["Retry-After"] == str(15 * 60)
    assert right.status_code == 429


def test_a_successful_change_clears_the_failed_attempts(initial_admin):
    with new_client() as client:
        _admin(client)
        client.post("/api/auth/password", json={"current_password": WRONG, "new_password": CHANGED})
        client.post(
            "/api/auth/password", json={"current_password": PASSWORD, "new_password": CHANGED}
        )

    attempts = run_on_database(lambda s: s.scalars(select(PasswordLoginAttempt.email)))
    assert list(attempts) == []


def test_the_password_state_shows_when_it_changed_and_only_to_a_password_account(initial_admin):
    with new_client() as client:
        _admin(client)
        before = client.get("/api/auth/password")
        client.post(
            "/api/auth/password", json={"current_password": PASSWORD, "new_password": CHANGED}
        )
        after = client.get("/api/auth/password")

    assert before.status_code == after.status_code == 200
    assert after.json()["changed_at"] > before.json()["changed_at"]


def test_a_google_account_has_no_password_to_read_or_change(initial_admin):
    with new_client():
        pass
    run_on_database(
        lambda s: _add(s, User(email="g@example.com", name="G", sign_in_method="google"))
    )
    with new_client() as client:
        client.cookies.set("session", signed_cookie("g@example.com", "google"))
        read = client.get("/api/auth/password")
        change = client.post(
            "/api/auth/password", json={"current_password": PASSWORD, "new_password": CHANGED}
        )

    assert [read.status_code, change.status_code] == [403, 403]


async def _add(session, row):
    session.add(row)


def test_a_reset_ends_every_session_of_the_user_and_clears_their_lock(initial_admin):
    with new_client() as admin, new_client() as user:
        _admin(admin)
        _create(admin)
        login(user, NEW_USER["password"], NEW_USER["email"])
        second = _second_browser(user)
        for _ in range(5):
            _fresh_login(WRONG, NEW_USER["email"])
        locked = _fresh_login(NEW_USER["password"], NEW_USER["email"])
        reset = admin.post(
            f"/api/users/{NEW_USER['email']}/password", json={"password": OTHER_PASSWORD}
        )
        statuses = [user.get("/api/auth/me").status_code, second.get("/api/auth/me").status_code]
        new_login = _fresh_login(OTHER_PASSWORD, NEW_USER["email"])
        old_login = _fresh_login(NEW_USER["password"], NEW_USER["email"])

    assert locked.status_code == 429
    assert reset.status_code == 204
    assert statuses == [401, 401]
    assert new_login.status_code == 200
    assert old_login.status_code == 401


def test_a_reset_keeps_the_users_api_tokens(initial_admin):
    with new_client() as admin:
        _admin(admin)
        _create(admin)

    async def make_token(session):
        from studio.models.access import ApiTokenCreate

        await api_tokens.create_token(
            session, NEW_USER["email"], ApiTokenCreate(name="t", expires_in_days=30)
        )

    run_on_database(make_token)
    with new_client() as admin:
        _admin(admin)
        admin.post(f"/api/users/{NEW_USER['email']}/password", json={"password": OTHER_PASSWORD})

    tokens = run_on_database(
        lambda s: s.scalars(
            select(ApiToken.user_email).where(ApiToken.user_email == NEW_USER["email"])
        )
    )
    assert list(tokens) == [NEW_USER["email"]]


def test_reset_refuses_yourself_an_unknown_user_and_a_google_user(initial_admin):
    with new_client():
        pass
    run_on_database(
        lambda s: _add(s, User(email="g@example.com", name="G", sign_in_method="google"))
    )
    with new_client() as admin:
        _admin(admin)
        responses = {
            who: admin.post(f"/api/users/{who}/password", json={"password": CHANGED})
            for who in (EMAIL, "nobody@example.com", "g@example.com")
        }
        short = admin.post(f"/api/users/{EMAIL}x/password", json={"password": CHANGED})

    assert {who: r.status_code for who, r in responses.items()} == {
        EMAIL: 409,
        "nobody@example.com": 404,
        "g@example.com": 409,
    }
    assert {who: r.json()["code"] for who, r in responses.items()} == {
        EMAIL: "use_change_password",
        "nobody@example.com": "user_not_found",
        "g@example.com": "not_a_password_target",
    }
    assert short.status_code == 404


def test_reset_follows_the_password_rules(initial_admin):
    with new_client() as admin:
        _admin(admin)
        _create(admin)
        response = admin.post(
            f"/api/users/{NEW_USER['email']}/password", json={"password": "short"}
        )

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", "password"]


def test_refusals_say_what_to_do_next(initial_admin):
    from studio.password_auth import router, service

    async def add(session):
        session.add(User(email="g@example.com", name="G", sign_in_method="google"))

    with new_client():
        pass
    run_on_database(add)
    with new_client() as admin:
        _admin(admin)
        unknown = admin.post("/api/users/nobody@example.com/password", json={"password": CHANGED})
        google = admin.post("/api/users/g@example.com/password", json={"password": CHANGED})
    with new_client() as visitor:
        visitor.cookies.set("session", signed_cookie("g@example.com", "google"))
        change = visitor.post(
            "/api/auth/password", json={"current_password": PASSWORD, "new_password": CHANGED}
        )

    assert unknown.json()["message"] == service.USER_NOT_FOUND
    assert "Check the email" in service.USER_NOT_FOUND
    assert google.json()["message"] == service.NOT_A_PASSWORD_TARGET
    assert "Ask the user" in service.NOT_A_PASSWORD_TARGET
    assert change.json()["message"] == router.PASSWORD_ACCOUNT_ONLY
    assert "Manage sign-in" in router.PASSWORD_ACCOUNT_ONLY
    assert "Manage sign-in" in service.NOT_A_PASSWORD_ACCOUNT
