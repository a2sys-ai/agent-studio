import pytest

from .helpers import EMAIL, PASSWORD, login, new_client

SECRET = "never-echo-this-passphrase"


def _long(length: int) -> str:
    return (SECRET * 10)[:length]


# (path, body, the loc and type pydantic reports). The loc and type are what the screens use to
# put each message under its input, so they must stay as they were.
CASES = [
    (
        "/api/users",
        {"email": "new@example.com", "password": SECRET},
        (["body", "name"], "missing"),
    ),
    (
        "/api/users",
        {"email": "new@example.com", "name": "New", "password": _long(130)},
        (["body", "password"], "string_too_long"),
    ),
    (
        "/api/users/new@example.com/password",
        {"password": _long(130)},
        (["body", "password"], "string_too_long"),
    ),
    (
        "/api/auth/password",
        {"current_password": SECRET},
        (["body", "new_password"], "missing"),
    ),
    (
        "/api/auth/password/login",
        {"email": EMAIL, "password": _long(129)},
        (["body", "password"], "string_too_long"),
    ),
    (
        "/api/auth/password/signup",
        {"email": "new@example.com", "password": SECRET},
        (["body", "name"], "missing"),
    ),
]


@pytest.mark.parametrize(("path", "body", "expected"), CASES, ids=[c[0] for c in CASES])
def test_a_422_does_not_send_the_password_back(initial_admin, path, body, expected):
    with new_client() as client:
        assert login(client).status_code == 200
        response = client.post(path, json=body)

    assert response.status_code == 422
    payload = response.json()
    assert payload["code"] == "validation_failed"
    assert [(item["loc"], item["type"]) for item in payload["detail"]] == [expected]
    assert SECRET not in response.text
    assert PASSWORD not in response.text
