import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from studio.core.config import get_settings
from studio.database.tables import User
from studio.main import create_app
from studio.password_auth.service import SIGN_UP_REFUSED

from .helpers import EMAIL, login, new_client, run_on_database

NEW = {"email": "New.Person@Example.com", "name": "New Person", "password": "a new passphrase"}
# Words that would tell a visitor the email already has an account.
REVEALING = ("exist", "already", "taken", "registered", "in use", "belong", "google", "github")


def _sign_up(client: TestClient, **fields):
    return client.post("/api/auth/password/signup", json={**NEW, **fields})


def test_signing_up_signs_the_person_in_as_a_member():
    with new_client() as client:
        signed_up = _sign_up(client)
        me = client.get("/api/auth/me")

    assert signed_up.status_code == 201
    assert signed_up.json()["role"] == "member"
    assert me.status_code == 200
    assert me.json()["email"] == "new.person@example.com"
    assert me.json()["role"] == "member"
    assert me.json()["signed_in_with"] == "password"


def test_a_signed_up_account_is_a_password_account_that_signs_in_again():
    with new_client() as client:
        _sign_up(client)
    with new_client() as client:
        again = login(client, NEW["password"], "new.person@example.com")

    row = run_on_database(
        lambda s: s.scalar(select(User).where(User.email == "new.person@example.com"))
    )
    assert again.status_code == 200
    assert row.sign_in_method == "password"
    assert row.account_id == str(row.id)
    assert row.name == "New Person"


def test_the_first_account_on_an_install_without_an_admin_is_still_a_member():
    with new_client() as client:
        _sign_up(client)

    row = run_on_database(
        lambda s: s.scalar(select(User).where(User.email == "new.person@example.com"))
    )
    assert row.role.value == "member"


def test_signing_up_twice_fails_without_saying_the_account_exists(initial_admin):
    with new_client() as client:
        assert _sign_up(client).status_code == 201
    with new_client() as client:
        same_email = _sign_up(client, email=" new.person@example.com ", password="other passphrase")
        admin_email = _sign_up(client, email=EMAIL)

    for response in (same_email, admin_email):
        assert response.status_code == 409
        assert response.json()["code"] == "sign_up_refused"
        assert response.json()["message"] == SIGN_UP_REFUSED
    assert not any(word in SIGN_UP_REFUSED.lower() for word in REVEALING)


def test_an_email_of_a_google_account_gets_the_same_refusal():
    with new_client():
        pass
    run_on_database(
        lambda s: _add(
            s, User(email="g@example.com", name="G", sign_in_method="google", account_id="108")
        )
    )

    with new_client() as client:
        response = _sign_up(client, email="g@example.com")

    assert response.status_code == 409
    assert response.json()["message"] == SIGN_UP_REFUSED


def test_a_github_no_reply_address_gets_the_same_refusal():
    with new_client() as client:
        response = _sign_up(client, email="583231@Users.Noreply.GitHub.com")

    assert response.status_code == 409
    assert response.json()["message"] == SIGN_UP_REFUSED


async def _add(session, row):
    session.add(row)


def test_a_failed_sign_up_leaves_the_browser_signed_out():
    with new_client() as client:
        _sign_up(client)
    with new_client() as client:
        _sign_up(client)
        me = client.get("/api/auth/me")

    assert me.status_code == 401


def test_sign_up_follows_the_rules_of_a_created_user():
    with new_client() as client:
        short = _sign_up(client, password="short")
        same_as_email = _sign_up(client, password=NEW["email"])
        bad_email = _sign_up(client, email="not an email")
        no_name = _sign_up(client, name="  ")

    for response, field in (
        (short, "password"),
        (same_as_email, "password"),
        (bad_email, "email"),
        (no_name, "name"),
    ):
        assert response.status_code == 422
        assert response.json()["detail"][0]["loc"] == ["body", field]


def test_turned_on_the_methods_list_offers_password_sign_up():
    with new_client() as client:
        methods = client.get("/api/auth/methods").json()

    assert methods == {"methods": ["password"], "signup_methods": ["password"]}


def test_turned_off_sign_up_answers_404_but_sign_in_still_works(monkeypatch, initial_admin):
    monkeypatch.setenv("PASSWORD_SIGNUP_ENABLED", "false")

    with new_client() as client:
        signed_up = _sign_up(client)
        invalid_body = client.post("/api/auth/password/signup", json={})
        methods = client.get("/api/auth/methods").json()
        signed_in = login(client)

    assert signed_up.status_code == 404
    assert invalid_body.status_code == 404
    assert methods == {"methods": ["password"], "signup_methods": []}
    assert signed_in.status_code == 200


def test_turned_off_sign_up_answers_404_behind_the_screen_files_too(monkeypatch, tmp_path):
    monkeypatch.setenv("PASSWORD_SIGNUP_ENABLED", "false")
    (tmp_path / "index.html").write_text("<!doctype html>")

    with TestClient(create_app(static_dir=tmp_path)) as client:
        signed_up = _sign_up(client)

    assert signed_up.status_code == 404


@pytest.mark.parametrize("signup", ["true", "false"])
def test_without_password_sign_in_there_is_no_sign_up(monkeypatch, signup):
    monkeypatch.setenv("PASSWORD_AUTH_ENABLED", "false")
    monkeypatch.setenv("PASSWORD_SIGNUP_ENABLED", signup)
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "123-abc.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "GOCSPX-x")

    with TestClient(create_app(static_dir=None)) as client:
        signed_up = _sign_up(client)
        methods = client.get("/api/auth/methods").json()

    assert signed_up.status_code == 404
    assert methods == {"methods": ["google"], "signup_methods": []}


def _only_domain(monkeypatch, domain: str) -> None:
    monkeypatch.setenv("ALLOWED_EMAIL_DOMAIN", domain)
    get_settings.cache_clear()


def test_with_an_allowed_domain_an_address_there_signs_up(monkeypatch):
    _only_domain(monkeypatch, "Example.com")

    with new_client() as client:
        response = _sign_up(client)

    assert response.status_code == 201
    assert response.json()["email"] == "new.person@example.com"


def test_with_an_allowed_domain_other_domains_are_refused_and_told_the_domain(monkeypatch):
    _only_domain(monkeypatch, "example.com")

    with new_client() as client:
        other = _sign_up(client, email="new.person@other.org")
        lookalike = _sign_up(client, email="new.person@notexample.com")
        me = client.get("/api/auth/me")

    for response in (other, lookalike):
        assert response.status_code == 422
        detail = response.json()["detail"][0]
        assert detail["loc"] == ["body", "email"]
        assert detail["type"] == "email_domain"
        assert detail["ctx"] == {"domain": "example.com"}
        assert response.json()["code"] == "email_domain"
        assert response.json()["params"] == {"domain": "example.com"}
        assert "example.com" in response.json()["message"]
    assert me.status_code == 401
    rows = run_on_database(lambda s: s.scalars(select(User.email)))
    assert list(rows) == []


def test_the_domain_check_comes_before_the_duplicate_check(monkeypatch):
    with new_client() as client:
        assert _sign_up(client, email="new.person@other.org").status_code == 201
    _only_domain(monkeypatch, "example.com")

    with new_client() as client:
        response = _sign_up(client, email="new.person@other.org")

    assert response.status_code == 422
    assert response.json()["detail"][0]["type"] == "email_domain"
