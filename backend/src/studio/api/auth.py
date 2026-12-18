import logging
import secrets
from collections.abc import AsyncIterator
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from studio.api.deps import (
    SESSION_STATE,
    SESSION_USER,
    CurrentUser,
    SignedInUser,
    get_session,
)
from studio.core.config import Settings, get_settings
from studio.core.errors import AppError, Unauthorized
from studio.database.base import naive_utcnow
from studio.models.auth import AuthMethods, SignInMethod, UserProfile
from studio.providers.github import GitHubError
from studio.providers.google import (
    GoogleAuthError,
    GoogleClient,
    authorization_url,
)
from studio.services import github_app
from studio.services.auth import sign_in, sign_in_github

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])

CALLBACK_PATH = "/api/auth/callback"
GITHUB_CALLBACK_PATH = "/api/auth/github/callback"
# State and PKCE verifier for GitHub sign-in, kept apart from Google's SESSION_STATE.
SESSION_GITHUB_PENDING = "github_sign_in"
# Screen to send the browser back to on failure. The frontend reads `error` to show the reason.
LOGIN_SCREEN_PATH = "/login"

SIGN_IN_REFUSED = "Sign-in failed."


class NotConfigured(AppError):
    status_code = 503
    code = "not_configured"


def _require_oauth(settings: Settings) -> tuple[str, str]:
    if not settings.google_client_id or not settings.google_client_secret:
        raise NotConfigured("Google OAuth is not configured.")
    return settings.google_client_id, settings.google_client_secret


def _back_to_login(reason: str, log_message: str) -> RedirectResponse:
    """The callback is a top-level navigation, so returning JSON would show it in the address bar.

    reason only takes fixed strings we wrote. Echoing Google's value would put someone else's
    text on the screen.
    """
    logger.warning("%s", log_message)
    allowed = {
        "access_denied",
        "invalid_request",
        "state_mismatch",
        "exchange_failed",
        "not_allowed",
        "unavailable",
    }
    code = reason if reason in allowed else "invalid_request"
    return RedirectResponse(f"{LOGIN_SCREEN_PATH}?error={code}")


def _public_base(request: Request, settings: Settings) -> str:
    return (settings.public_base_url or str(request.base_url)).rstrip("/")


def _redirect_uri(request: Request, settings: Settings) -> str:
    """Must match the value registered with Google character for character.

    It is not derived from the request: behind a gateway the scheme looks like http and Google
    answers redirect_uri_mismatch. PUBLIC_BASE_URL is used when set.
    """
    if settings.public_base_url:
        return f"{settings.public_base_url.rstrip('/')}{CALLBACK_PATH}"
    return str(request.base_url).rstrip("/") + CALLBACK_PATH


async def get_google_client(
    settings: Annotated[Settings, Depends(get_settings)],
) -> AsyncIterator[GoogleClient]:
    client_id, client_secret = _require_oauth(settings)
    async with GoogleClient(client_id=client_id, client_secret=client_secret) as google:
        yield google


def _to_google(request: Request, settings: Settings) -> RedirectResponse:
    client_id, _ = _require_oauth(settings)
    state = secrets.token_urlsafe(24)
    request.session[SESSION_STATE] = state

    return RedirectResponse(
        authorization_url(
            client_id=client_id,
            redirect_uri=_redirect_uri(request, settings),
            state=state,
            hosted_domain=settings.allowed_email_domain,
        )
    )


def enabled_methods(app: FastAPI, settings: Settings) -> list[SignInMethod]:
    enabled: list[SignInMethod] = []
    if settings.google_sign_in_configured:
        enabled.append("google")
    if settings.github_app_configured:
        enabled.append("github")
    enabled.extend(app.state.sign_in_methods)
    return enabled


@router.get("/methods")
def methods(request: Request, settings: Annotated[Settings, Depends(get_settings)]) -> AuthMethods:
    """Sign-in methods this install has turned on. The login screen draws one button each."""
    return AuthMethods(
        methods=enabled_methods(request.app, settings),
        signup_methods=request.app.state.signup_methods,
    )


@router.get("/login")
def login(
    request: Request, settings: Annotated[Settings, Depends(get_settings)]
) -> RedirectResponse:
    if not settings.google_sign_in_configured:
        return _back_to_login("unavailable", "google sign-in without a configured OAuth client")
    return _to_google(request, settings)


@router.get("/callback", include_in_schema=False)
async def callback(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    google: Annotated[GoogleClient, Depends(get_google_client)],
    session: Annotated[AsyncSession, Depends(get_session)],
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    # If the user cancels on the consent screen, the callback carries only `error`, no code.
    if error or not code or not state:
        return _back_to_login(error or "invalid_request", "oauth callback without code or state")

    expected = request.session.pop(SESSION_STATE, None)
    # compare_digest so state does not leak through timing. Bytes, because str raises TypeError on
    # non-ASCII state and would give a 500 instead of a redirect.
    if not expected or not secrets.compare_digest(expected.encode(), state.encode()):
        return _back_to_login("state_mismatch", "oauth state mismatch")

    try:
        grant = await google.exchange_code(code=code, redirect_uri=_redirect_uri(request, settings))
    # Catching only GoogleAuthError would show httpx timeouts, connection failures and non-JSON 200
    # responses (ValueError) to the browser as a raw 500.
    except (GoogleAuthError, httpx.HTTPError, ValueError) as exc:
        return _back_to_login("exchange_failed", f"google exchange failed: {exc}")

    profile = grant.profile
    try:
        user = await sign_in(session, profile, allowed_domain=settings.allowed_email_domain)
    except Unauthorized:
        return _back_to_login("not_allowed", f"account refused: {profile.email}")

    # The identity goes in the cookie. Only the role is re-read from the users row per request
    # (`_cookie_user`).
    request.session[SESSION_USER] = SignedInUser(
        email=user.email,
        name=user.name,
        picture_url=user.picture_url,
        role=user.role,
        # Compared with `sessions_valid_after`, which an account made again after a deletion has.
        signed_in_at=naive_utcnow(),
    ).model_dump(mode="json")
    return RedirectResponse("/")


@router.get("/github/login")
def github_login(
    request: Request, settings: Annotated[Settings, Depends(get_settings)]
) -> RedirectResponse:
    if not settings.github_app_configured:
        return _back_to_login("unavailable", "github sign-in without a configured GitHub App")
    authorization = github_app.user_authorization(
        github_app.from_settings(settings), _public_base(request, settings) + GITHUB_CALLBACK_PATH
    )
    request.session[SESSION_GITHUB_PENDING] = {
        "state": authorization.state,
        "verifier": authorization.verifier,
    }
    return RedirectResponse(authorization.url)


@router.get("/github/callback", include_in_schema=False)
async def github_callback(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[AsyncSession, Depends(get_session)],
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Sign in with a GitHub account."""
    pending = request.session.pop(SESSION_GITHUB_PENDING, None) or {}
    if error or not code or not state:
        return _back_to_login(error or "invalid_request", "github callback without code or state")
    expected = str(pending.get("state", ""))
    if not expected or not secrets.compare_digest(expected.encode(), state.encode()):
        return _back_to_login("state_mismatch", "github oauth state mismatch")
    if not settings.github_app_configured:
        return _back_to_login("unavailable", "github callback without a configured GitHub App")

    async with github_app.client() as github:
        try:
            token = await github.exchange_code(
                settings.github_app_client_id or "",
                settings.github_app_client_secret or "",
                code,
                _public_base(request, settings) + GITHUB_CALLBACK_PATH,
                str(pending.get("verifier", "")),
            )
            account = await github.authenticated_user(token)
        except GitHubError as exc:
            return _back_to_login("exchange_failed", f"github exchange failed: {exc}")

    user = await sign_in_github(session, account)

    request.session[SESSION_USER] = SignedInUser(
        email=user.email,
        name=user.name,
        picture_url=user.picture_url,
        role=user.role,
        signed_in_with="github",
        signed_in_at=naive_utcnow(),
    ).model_dump(mode="json")
    return RedirectResponse("/")


@router.post("/logout", status_code=204)
def logout(request: Request) -> Response:
    request.session.clear()
    return Response(status_code=204)


@router.get("/me")
async def me(user: CurrentUser) -> UserProfile:
    return UserProfile(
        email=user.email,
        name=user.name,
        picture_url=user.picture_url,
        role=user.role,
        demo=user.demo,
        signed_in_with=user.signed_in_with,
    )
