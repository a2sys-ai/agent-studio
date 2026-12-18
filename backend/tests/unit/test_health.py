from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import TEST_ENCRYPTION_KEY
from studio import __version__
from studio.core.config import DEFAULT_ISSUE_REPORT_URL, Settings, get_settings
from studio.main import create_app

client = TestClient(create_app())

REPO = Path(__file__).parents[3]


def test_healthz_returns_ok():
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "version": __version__,
        "env": "local",
        "commit": "unknown",
        "issue_report_url": f"{DEFAULT_ISSUE_REPORT_URL}&version={__version__}",
    }


def test_healthz_reports_the_built_commit(monkeypatch):
    monkeypatch.setenv("COMMIT_SHA", "abc1234")
    get_settings.cache_clear()

    try:
        assert client.get("/healthz").json()["commit"] == "abc1234"
    finally:
        get_settings.cache_clear()


def _deploy(monkeypatch, env):
    monkeypatch.setenv("ENV", env)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://x/y")
    monkeypatch.setenv("COMMIT_SHA", "1.4.1")
    # production 은 로그인 설정을 요구한다.
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "123-abc.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "GOCSPX-x")
    monkeypatch.setenv("SESSION_SECRET", "s" * 32)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://agent-studio.example.com")
    monkeypatch.setenv("ENCRYPTION_KEY", TEST_ENCRYPTION_KEY)
    get_settings.cache_clear()


@pytest.fixture
def production(monkeypatch):
    _deploy(monkeypatch, "production")
    yield
    get_settings.cache_clear()


@pytest.fixture
def staging(monkeypatch):
    _deploy(monkeypatch, "staging")
    yield
    get_settings.cache_clear()


def test_healthz_reports_staging_with_the_commit(staging):
    assert client.get("/healthz").json() == {
        "status": "ok",
        "version": __version__,
        "env": "staging",
        "commit": "1.4.1",
        "issue_report_url": f"{DEFAULT_ISSUE_REPORT_URL}&version={__version__}",
    }


def test_healthz_reports_the_package_version_and_the_build_commit_in_production(
    production, monkeypatch
):
    # Public builds pass the commit hash as GIT_SHA, so the version comes from the package.
    monkeypatch.setenv("COMMIT_SHA", "3fec22f")
    get_settings.cache_clear()
    assert client.get("/healthz").json() == {
        "status": "ok",
        "version": __version__,
        "env": "production",
        "commit": "3fec22f",
        "issue_report_url": f"{DEFAULT_ISSUE_REPORT_URL}&version={__version__}",
    }


def test_the_default_issue_report_url_is_the_bug_report_form_of_the_public_repository():
    assert DEFAULT_ISSUE_REPORT_URL == (
        "https://github.com/a2sys-ai/agent-studio/issues/new?template=bug_report.yml"
    )


@pytest.mark.parametrize("env_example", ["backend/.env.example", "deploy/compose/.env.example"])
def test_the_env_example_shows_the_default_issue_report_url(env_example):
    # Uncommenting the example keeps the default, so the form still opens with the version.
    lines = (REPO / env_example).read_text().splitlines()

    assert f"# ISSUE_REPORT_URL={DEFAULT_ISSUE_REPORT_URL}" in lines


@pytest.mark.parametrize(
    ("configured", "reported"),
    [
        # The default named outright, as in the uncommented .env.example, still takes the version.
        (DEFAULT_ISSUE_REPORT_URL, f"{DEFAULT_ISSUE_REPORT_URL}&version={__version__}"),
        # Another address is opened as it is: only the default form takes a version.
        (
            "https://support.example.com/new?team=studio",
            "https://support.example.com/new?team=studio",
        ),
        ("http://intranet.example.com:65535/report", "http://intranet.example.com:65535/report"),
        # Empty hides Report an issue.
        ("", ""),
    ],
)
def test_healthz_reports_the_issue_report_url_the_setting_names(monkeypatch, configured, reported):
    monkeypatch.setenv("ISSUE_REPORT_URL", configured)
    get_settings.cache_clear()

    try:
        assert client.get("/healthz").json()["issue_report_url"] == reported
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize(
    "value",
    [
        "javascript:alert(1)",
        "ftp://example.com/report",
        "example.com/report",
        "https://",
        "https://:443/report",
        "https://support.example.com:99999/new",
        "https:// /report",
        " ",
    ],
)
def test_an_issue_report_url_that_is_not_a_web_address_stops_the_server_from_starting(
    monkeypatch, value
):
    monkeypatch.setenv("ISSUE_REPORT_URL", value)

    with pytest.raises(ValueError, match="ISSUE_REPORT_URL must be an http or https address"):
        Settings()
