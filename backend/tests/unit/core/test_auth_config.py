import pytest
from pydantic import ValidationError

from conftest import TEST_ENCRYPTION_KEY
from studio.core.config import Settings

POSTGRES_URL = "postgresql+asyncpg://studio:pw@10.0.0.1:5432/studio_dev"
OAUTH = {
    "google_client_id": "123-abc.apps.googleusercontent.com",
    "google_client_secret": "GOCSPX-x",
    "session_secret": "s" * 32,
}


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    """Keep tests stable for developers with values in .env or the shell."""
    for name in (
        "ENV",
        "DATABASE_URL",
        "GOOGLE_CLIENT_ID",
        "GOOGLE_CLIENT_SECRET",
        "SESSION_SECRET",
        "ALLOWED_EMAIL_DOMAIN",
        "PUBLIC_BASE_URL",
    ):
        monkeypatch.delenv(name, raising=False)


def test_oauth_settings_may_be_missing_locally():
    """The app must start locally without Docker or an OAuth client."""
    settings = Settings(_env_file=None)

    assert settings.google_client_id is None
    assert settings.session_secret is None
    assert settings.allowed_email_domain == ""


def test_deployed_env_requires_the_session_secret():
    values = dict(OAUTH)
    values.pop("session_secret")

    with pytest.raises(ValidationError, match="SESSION_SECRET"):
        Settings(_env_file=None, env="dev", database_url=POSTGRES_URL, **values)


def test_production_starts_without_google_values_and_google_sign_in_is_off():
    settings = Settings(
        _env_file=None,
        env="production",
        database_url=POSTGRES_URL,
        session_secret="s" * 32,
        public_base_url="https://studio.example.com",
        encryption_key=TEST_ENCRYPTION_KEY,
    )

    assert settings.google_client_id is None
    assert settings.google_client_secret is None
    assert settings.google_sign_in_configured is False


@pytest.mark.parametrize(
    ("given", "missing"),
    [
        ({"google_client_id": OAUTH["google_client_id"]}, "GOOGLE_CLIENT_SECRET"),
        ({"google_client_secret": OAUTH["google_client_secret"]}, "GOOGLE_CLIENT_ID"),
    ],
)
def test_only_one_google_value_refuses_to_start_and_names_the_missing_one(given, missing):
    with pytest.raises(ValidationError, match=missing):
        Settings(_env_file=None, **given)


def test_deployed_env_accepts_a_full_set():
    settings = Settings(
        _env_file=None,
        env="dev",
        database_url=POSTGRES_URL,
        public_base_url="https://agent-studio-dev.internal.example.com",
        encryption_key=TEST_ENCRYPTION_KEY,
        **OAUTH,
    )

    assert settings.google_client_id == OAUTH["google_client_id"]


@pytest.mark.parametrize("blank", ["", "   "])
def test_deployed_env_rejects_blank_oauth_values(blank):
    """A Secret key that exists but is empty; checking only `is None` would let it pass."""
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            env="dev",
            database_url=POSTGRES_URL,
            google_client_id=blank,
            google_client_secret=blank,
            session_secret=blank,
            public_base_url="https://x",
        )


def test_deployed_env_rejects_a_short_session_secret():
    with pytest.raises(ValidationError, match="SESSION_SECRET"):
        Settings(
            _env_file=None,
            env="dev",
            database_url=POSTGRES_URL,
            **{**OAUTH, "session_secret": "short"},
            public_base_url="https://x",
            # Keep only the length rule and pass the required-list check.
            encryption_key=TEST_ENCRYPTION_KEY,
        )


def test_deployed_env_requires_public_base_url():
    """Without it the URI is derived from the request, and login fails behind a gateway with
    redirect_uri_mismatch."""
    with pytest.raises(ValidationError, match="PUBLIC_BASE_URL"):
        Settings(_env_file=None, env="dev", database_url=POSTGRES_URL, **OAUTH)


def test_tests_do_not_read_a_developer_dotenv():
    """conftest cuts off .env; otherwise the no-config assumption would silently break."""
    assert Settings.model_config["env_file"] is None
    assert Settings().google_client_id is None
