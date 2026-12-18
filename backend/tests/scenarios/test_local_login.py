"""Local login Epic: no Google config, bootstrap admin, add user, change/reset password, logout."""

import pytest

from .helpers import expect

pytestmark = pytest.mark.scenario


def test_local_login(scenario_database, monkeypatch):
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("INITIAL_ADMIN_EMAIL", "bootstrap@example.com")
    monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", "Scenario-admin-password-01!")

    from fastapi.testclient import TestClient

    from studio.core.config import get_settings
    from studio.main import create_app

    get_settings.cache_clear()
    with TestClient(create_app()) as client:
        expect(client.get("/healthz"))
        credentials = {"email": "bootstrap@example.com", "password": "Scenario-admin-password-01!"}
        expect(client.post("/api/auth/password/login", json=credentials))
        assert expect(client.get("/api/auth/me"))["role"] == "admin"
        user = {
            "email": "local-user@example.com",
            "name": "Local User",
            "password": "Scenario-user-password-01!",
        }
        expect(client.post("/api/users", json=user), 201)
        expect(client.post("/api/auth/logout"), 204)
        expect(client.get("/api/auth/me"), 401)
        expect(
            client.post(
                "/api/auth/password/login",
                json={"email": user["email"], "password": user["password"]},
            )
        )
        expect(
            client.post(
                "/api/auth/password",
                json={"current_password": "wrong", "new_password": "Scenario-user-password-02!"},
            ),
            422,
        )
        expect(
            client.post(
                "/api/auth/password",
                json={
                    "current_password": user["password"],
                    "new_password": "Scenario-user-password-02!",
                },
            ),
            204,
        )
        expect(client.post("/api/auth/logout"), 204)
        expect(
            client.post(
                "/api/auth/password/login",
                json={"email": user["email"], "password": user["password"]},
            ),
            401,
        )
        expect(
            client.post(
                "/api/auth/password/login",
                json={"email": user["email"], "password": "Scenario-user-password-02!"},
            )
        )
        expect(client.post("/api/auth/logout"), 204)
        expect(client.post("/api/auth/password/login", json=credentials))
        expect(
            client.post(
                f"/api/users/{user['email']}/password",
                json={"password": "Scenario-reset-password-03!"},
            ),
            204,
        )
        expect(client.post("/api/auth/logout"), 204)
        expect(
            client.post(
                "/api/auth/password/login",
                json={"email": user["email"], "password": "Scenario-reset-password-03!"},
            )
        )
