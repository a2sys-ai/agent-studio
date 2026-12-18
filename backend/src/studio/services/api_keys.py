"""Storage rules for user API keys. Only the ciphertext and a last-4-character hint are kept."""

from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from studio.core.config import get_settings
from studio.core.errors import NotFound
from studio.database.tables import ApiKey

API_KEY_NOT_FOUND = "No key is registered for this provider. Reload the list and try again."


async def list_api_keys(session: AsyncSession, user_email: str) -> list[ApiKey]:
    """In registration order, so replacing a key does not move it."""
    rows = await session.scalars(
        select(ApiKey).where(ApiKey.user_email == user_email).order_by(ApiKey.created_at)
    )
    return list(rows)


async def upsert_api_key(
    session: AsyncSession,
    user_email: str,
    provider: str,
    *,
    api_key: str | None,
    base_url: str | None,
    rename_to: str | None = None,
    account_email: str | None = None,
) -> ApiKey:
    """Replace if present, otherwise create. `api_key` None keeps the current key (the API layer
    rejects that for new rows). Renaming alone keeps the Saved date (`updated_at`); only a new key
    or address counts as a new save."""
    row = await find_api_key(session, user_email, provider)
    if row is None:
        row = ApiKey(user_email=user_email, provider=provider)
        session.add(row)
    touched = row.id is None or api_key is not None or base_url != row.base_url
    row.base_url = base_url
    row.account_email = account_email
    if api_key is not None:
        row.key_ciphertext = encrypt_api_key(api_key)
        row.key_hint = api_key[-4:]
    if rename_to is not None:
        row.provider = rename_to
    if not touched:
        # Put the current value in the SET so the table's onupdate does not overwrite the date.
        flag_modified(row, "updated_at")
    await session.flush()
    return row


async def delete_api_key(session: AsyncSession, user_email: str, provider: str) -> None:
    row = await find_api_key(session, user_email, provider)
    if row is None:
        raise NotFound(API_KEY_NOT_FOUND, code="no_stored_key")
    await session.delete(row)
    await session.flush()


async def find_api_key(session: AsyncSession, user_email: str, provider: str) -> ApiKey | None:
    """The key this user registered for the provider. Run submission (services/runs.py) uses it."""
    return await session.scalar(
        select(ApiKey).where(ApiKey.user_email == user_email, ApiKey.provider == provider)
    )


def encrypt_api_key(plain: str) -> str:
    return _fernet().encrypt(plain.encode()).decode()


def decrypt_api_key(ciphertext: str) -> str:
    """Decrypts a stored key for use, for example right before a Job is submitted."""
    return _fernet().decrypt(ciphertext.encode()).decode()


def _fernet() -> Fernet:
    return Fernet(get_settings().encryption_key.encode())
