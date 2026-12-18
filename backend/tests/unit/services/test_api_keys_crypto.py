import pytest
from pydantic import ValidationError

from studio.core.config import Settings, get_settings
from studio.services.api_keys import decrypt_api_key, encrypt_api_key

POSTGRES_URL = "postgresql+asyncpg://studio:pw@10.0.0.1:5432/studio_dev"
DEPLOYED = {
    "env": "dev",
    "database_url": POSTGRES_URL,
    "google_client_id": "123-abc.apps.googleusercontent.com",
    "google_client_secret": "GOCSPX-x",
    "session_secret": "s" * 32,
    "public_base_url": "https://studio.dev.example.com",
}


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch):
    """Keep tests stable for developers with values in .env or the shell."""
    for name in ("ENV", "DATABASE_URL", "ENCRYPTION_KEY"):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_local_generates_an_encryption_key_by_itself():
    """Local DBs are ephemeral, so a per-process key is enough; start without config."""
    settings = Settings(_env_file=None)

    assert settings.encryption_key


def test_deployed_env_requires_the_encryption_key():
    """A deployment on an auto-generated key would lose every stored key on each restart."""
    with pytest.raises(ValidationError, match="ENCRYPTION_KEY"):
        Settings(_env_file=None, **DEPLOYED)


def test_encrypt_round_trip():
    ciphertext = encrypt_api_key("sk-ant-secret-value")

    assert "sk-ant-secret-value" not in ciphertext
    assert decrypt_api_key(ciphertext) == "sk-ant-secret-value"


def test_ciphertext_differs_between_calls():
    """Identical ciphertexts for the same plaintext would reveal which users share a key."""
    assert encrypt_api_key("sk-same") != encrypt_api_key("sk-same")


def test_deployed_env_rejects_a_key_that_is_not_a_fernet_key():
    """A malformed key would only surface as a 500 on the first save, so catch it at startup."""
    with pytest.raises(ValidationError, match="ENCRYPTION_KEY"):
        Settings(_env_file=None, encryption_key="not-a-fernet-key", **DEPLOYED)


def test_a_long_key_still_round_trips():
    """Fernet ciphertext is much longer than the plaintext; a 500-character input must fit."""
    ciphertext = encrypt_api_key("k" * 500)

    assert len(ciphertext) > 500
    assert decrypt_api_key(ciphertext) == "k" * 500
