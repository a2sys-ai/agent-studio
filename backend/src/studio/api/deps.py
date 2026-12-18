import secrets
from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request, WebSocket
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import HTTPConnection

from studio.core.config import DEMO_USER_EMAIL, EPHEMERAL_ENVS, Settings, get_settings
from studio.core.errors import Forbidden, Unauthorized
from studio.database.tables import DeletedAccount, Role, User
from studio.models.auth import SignedInUser
from studio.services import api_tokens
from studio.services.auth import sign_in_method

# Key in the session cookie. api/auth.py keeps the in-progress GitHub sign-in state separately.
SESSION_USER = "user"
SESSION_STATE = "oauth_state"

SIGN_IN_REQUIRED = "Sign-in required. Sign in again."
# It does not say whether the token or the email was wrong, so it does not reveal which accounts
# exist, for the same reason as sign-in refusals (sign_in in services/auth.py).
EXTERNAL_CALL_REFUSED = "This request cannot use the API from outside."
EXTERNAL_DELETE_REFUSED = "A call from outside cannot delete."
VIEWER_CANNOT_WRITE = "A Viewer can only view. To make changes, ask an Admin to change the role."

EMAIL_HEADER = "X-User-Email"

# Declaring the header as a dependency makes it show under Authorize in /docs. Screen requests
# arrive without the header and must pass too, so auto_error is off for both.
external_token_header = HTTPBearer(auto_error=False, scheme_name="externalApiToken")
external_email_header = APIKeyHeader(
    name=EMAIL_HEADER, auto_error=False, scheme_name="externalUserEmail"
)


# Fixed user for browsing without sign-in in preview and in local runs without OAuth. A viewer, so
# demo visitors get no more permission than they need.
DEMO_USER = SignedInUser(
    email=DEMO_USER_EMAIL, name="Demo", picture_url=None, role=Role.VIEWER, demo=True
)


def _demo_is_allowed(settings: Settings) -> bool:
    """Require two conditions together, so one ENV value alone cannot open authentication.

    Even when marked local or demo, a deployment pointing at a real DB does not pass. Mixed-up
    settings fail closed.
    """
    return settings.env in EPHEMERAL_ENVS and settings.database_url.startswith("sqlite")


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """A per-request session: commit on normal exit, rollback on exception."""
    session_factory = request.app.state.session_factory
    async with session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        await session.commit()


async def _external_caller(
    request: Request, settings: Settings, token: str, email: str | None
) -> SignedInUser:
    """The token is the gate and the header's email is the recorded actor; permission is judged
    as admin. With the setting empty no token passes.

    The User is read with a short session, so a read-only request waiting on GCS does not hold a
    connection.
    """
    if token.startswith(api_tokens.TOKEN_PREFIX):
        return await _token_owner(request, token)
    expected = settings.external_api_token
    # Compared as bytes. Comparing str raises TypeError on non-ASCII header values, which would be a
    # 500 before authentication.
    if not expected or not secrets.compare_digest(token.encode(), expected.encode()):
        raise Unauthorized(EXTERNAL_CALL_REFUSED)

    normalized = (email or "").strip().lower()
    async with request.app.state.session_factory() as session:
        user = await session.scalar(select(User).where(User.email == normalized))
    # No row is created from a header value; it would leave an account Google never verified as an
    # owner.
    if user is None:
        raise Unauthorized(EXTERNAL_CALL_REFUSED)

    # Blocked only after the identity is established; earlier, 403 versus 401 would reveal whether
    # the token was right. Filtering by method keeps any new DELETE route covered.
    if request.method == "DELETE":
        raise Forbidden(EXTERNAL_DELETE_REFUSED)

    return SignedInUser(
        email=user.email,
        name=user.name,
        picture_url=user.picture_url,
        role=Role.ADMIN,
        via_token=True,
        signed_in_with=sign_in_method(user),
    )


async def _token_owner(request: Request, token: str) -> SignedInUser:
    """The user who created the personal API token. Permission follows that user's role and
    resource permissions."""
    async with request.app.state.session_factory() as session:
        email = await api_tokens.token_owner(session, token)
        user = await session.scalar(select(User).where(User.email == email))
        await session.commit()
    if user is None:
        raise Unauthorized(EXTERNAL_CALL_REFUSED)
    if request.method == "DELETE":
        raise Forbidden(EXTERNAL_DELETE_REFUSED)
    return SignedInUser(
        email=user.email,
        name=user.name,
        picture_url=user.picture_url,
        role=user.role,
        via_token=True,
        signed_in_with=sign_in_method(user),
    )


async def get_current_user(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(external_token_header)
    ] = None,
    email: Annotated[str | None, Depends(external_email_header)] = None,
) -> SignedInUser:
    """The user in the cookie; in volatile environments, the demo user without sign-in.

    A Bearer token is checked first, so calling /docs from a browser cannot lift the delete block on
    external calls. Demo is the fallback, so a real local sign-in still wins.
    """
    if credentials is not None:
        return await _external_caller(request, settings, credentials.credentials, email)

    return await _cookie_user(request, settings)


async def _cookie_user(connection: HTTPConnection, settings: Settings) -> SignedInUser:
    """The session cookie's user. HTTP requests and the WebSocket handshake send the same cookie.

    The role is read from the current users row, not the cookie, so a change applies from the next
    request.
    """
    raw = connection.session.get(SESSION_USER)
    if not raw:
        if _demo_is_allowed(settings):
            return DEMO_USER
        raise Unauthorized(SIGN_IN_REQUIRED, code="sign_in_required")

    try:
        user = SignedInUser(**raw)
    except (ValidationError, TypeError) as exc:
        # An old-format cookie. Clear it so later requests do not keep failing on it.
        connection.session.clear()
        if _demo_is_allowed(settings):
            return DEMO_USER
        raise Unauthorized(SIGN_IN_REQUIRED, code="sign_in_required") from exc

    # Read with a short session, like `_external_caller`.
    async with connection.app.state.session_factory() as session:
        row = (
            await session.execute(
                select(User.role, User.sessions_valid_after).where(User.email == user.email)
            )
        ).first()
    # A cookie without a users row is used as stored, unless an admin deleted that account.
    if row is None:
        async with connection.app.state.session_factory() as session:
            deleted = await session.get(DeletedAccount, user.email)
        if deleted is not None:
            connection.session.clear()
            raise Unauthorized(SIGN_IN_REQUIRED, code="sign_in_required")
        return user
    role, valid_after = row
    # A cookie from before the last credential reset is refused, and a cookie that does not say
    # when it was issued cannot show it is newer.
    if valid_after is not None and (user.signed_in_at is None or user.signed_in_at < valid_after):
        connection.session.clear()
        raise Unauthorized(SIGN_IN_REQUIRED, code="sign_in_required")
    return user.model_copy(update={"role": role})


async def websocket_user(websocket: WebSocket) -> SignedInUser:
    """`CurrentUser` for WebSockets. External API tokens are not accepted; only the cookie."""
    return await _cookie_user(websocket, get_settings())


CurrentUser = Annotated[SignedInUser, Depends(get_current_user)]
Session = Annotated[AsyncSession, Depends(get_session)]


def require_member(user: CurrentUser) -> SignedInUser:
    if user.role is Role.VIEWER:
        raise Forbidden(VIEWER_CANNOT_WRITE, code="viewer_cannot_write")
    return user


Member = Annotated[SignedInUser, Depends(require_member)]


def path_uuid(request: Request, name: str) -> UUID | None:
    """Read a path parameter as a UUID. None when missing or malformed.
    Malformed paths are passed through unjudged so path validation answers with 422."""
    try:
        return UUID(request.path_params[name])
    except (KeyError, ValueError):
        return None


DATASET_ADMIN_ONLY = "Only an Admin can change datasets and tasksets. Contact an Admin."


def is_dataset_admin(user: SignedInUser) -> bool:
    """Admins manage datasets and task sets."""
    return user.role.is_admin


def require_dataset_admin(user: CurrentUser) -> SignedInUser:
    if not is_dataset_admin(user):
        raise Forbidden(DATASET_ADMIN_ONLY, code="dataset_admin_only")
    return user


DatasetAdmin = Annotated[SignedInUser, Depends(require_dataset_admin)]
