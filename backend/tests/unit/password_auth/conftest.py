import pytest

from studio.core.config import Settings, get_settings
from studio.password_auth.settings import PasswordAuthSettings

from .helpers import EMAIL, PASSWORD


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    """A sqlite file that outlives one app, so a test can restart the server on the same data."""
    monkeypatch.setitem(PasswordAuthSettings.model_config, "env_file", None)
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'studio.db'}")
    monkeypatch.setenv("SESSION_SECRET", "s" * 32)
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "")
    for name in (
        "PASSWORD_AUTH_ENABLED",
        "PASSWORD_SIGNUP_ENABLED",
        "ALLOWED_EMAIL_DOMAIN",
        "INITIAL_ADMIN_EMAIL",
        "INITIAL_ADMIN_PASSWORD",
    ):
        monkeypatch.delenv(name, raising=False)
    # Under local and sqlite an empty session falls back to the demo user, which hides a 401.
    monkeypatch.setattr("studio.api.deps._demo_is_allowed", lambda settings: False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def initial_admin(monkeypatch):
    def set_password(password: str = PASSWORD, email: str = EMAIL) -> None:
        monkeypatch.setenv("INITIAL_ADMIN_EMAIL", email)
        monkeypatch.setenv("INITIAL_ADMIN_PASSWORD", password)

    set_password()
    return set_password
