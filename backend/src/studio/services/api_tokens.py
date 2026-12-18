"""Personal API tokens. The plaintext is only in the create response.

The DB keeps its sha256 and last 4 characters.
"""

import hashlib
import secrets
from datetime import timedelta
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.errors import Conflict, NotFound, ValidationFailed
from studio.database.base import naive_utcnow
from studio.database.tables import ApiToken
from studio.models.access import ApiTokenCreate, ApiTokenCreated, ApiTokenRead

TOKEN_PREFIX = "ast_"
MAX_TOKENS = 5
TOO_MANY_TOKENS = f"Up to {MAX_TOKENS} tokens can be created. Delete an unused token first."
DUPLICATE_TOKEN = "A token with this name already exists. Enter another name."
TOKEN_NOT_FOUND = (
    "The API token could not be found. It may already have been deleted; reload the list."
)
TOKEN_CANNOT_CREATE_TOKEN = (
    "A new token cannot be created with an API token. Sign in to the app and create it there."
)


def _digest(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


async def list_tokens(session: AsyncSession, email: str) -> list[ApiTokenRead]:
    rows = await session.scalars(
        select(ApiToken).where(ApiToken.user_email == email).order_by(ApiToken.created_at)
    )
    return [ApiTokenRead.model_validate(row) for row in rows]


async def create_token(
    session: AsyncSession, email: str, payload: ApiTokenCreate
) -> ApiTokenCreated:
    now = naive_utcnow()
    live = await session.scalar(
        select(func.count())
        .select_from(ApiToken)
        .where(ApiToken.user_email == email, ApiToken.expires_at > now)
    )
    if (live or 0) >= MAX_TOKENS:
        raise ValidationFailed(TOO_MANY_TOKENS, code="too_many_tokens")
    raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
    row = ApiToken(
        user_email=email,
        name=payload.name,
        token_hash=_digest(raw),
        hint=raw[-4:],
        expires_at=now + timedelta(days=payload.expires_in_days),
    )
    session.add(row)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise Conflict(DUPLICATE_TOKEN, code="token_name_taken") from exc
    return ApiTokenCreated(**ApiTokenRead.model_validate(row).model_dump(), token=raw)


async def revoke_token(session: AsyncSession, email: str, token_id: UUID) -> None:
    row = await session.get(ApiToken, token_id)
    if row is None or row.user_email != email:
        raise NotFound(TOKEN_NOT_FOUND, code="token_not_found")
    await session.delete(row)
    await session.flush()


async def token_owner(session: AsyncSession, raw: str) -> str | None:
    """Email of the user who created an unexpired token. On a match, records the last use."""
    now = naive_utcnow()
    email = await session.scalar(
        update(ApiToken)
        .where(ApiToken.token_hash == _digest(raw), ApiToken.expires_at > now)
        .values(last_used_at=now)
        .returning(ApiToken.user_email)
    )
    return email
