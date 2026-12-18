"""Work done as the Studio GitHub App configured in server settings, such as user sign-in."""

import base64
import hashlib
import secrets
from dataclasses import dataclass
from urllib.parse import urlencode

from studio.core.config import Settings
from studio.core.errors import Unavailable
from studio.providers.github import GitHubAppClient

NOT_CONFIGURED = "A GitHub connection is not configured on this server. Contact an Admin."


def client() -> GitHubAppClient:
    """Tests replace this function."""
    return GitHubAppClient()


@dataclass(frozen=True, slots=True)
class AppCredentials:
    """Values to call GitHub as one App."""

    app_id: str
    private_key: str
    slug: str
    client_id: str
    client_secret: str
    webhook_secret: str


def from_settings(settings: Settings) -> AppCredentials:
    """The Studio GitHub App. Unavailable when not configured."""
    if not settings.github_app_configured:
        raise Unavailable(NOT_CONFIGURED, code="github_app_not_configured")
    return AppCredentials(
        app_id=settings.github_app_id or "",
        private_key=settings.github_app_private_key or "",
        slug=settings.github_app_slug or "",
        client_id=settings.github_app_client_id or "",
        client_secret=settings.github_app_client_secret or "",
        webhook_secret=settings.github_app_webhook_secret or "",
    )


@dataclass(frozen=True, slots=True)
class UserAuthorization:
    """GitHub sign-in URL for the user, plus the state and PKCE verifier checked at callback."""

    url: str
    state: str
    verifier: str


def user_authorization(app: AppCredentials, redirect_uri: str) -> UserAuthorization:
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )
    query = urlencode(
        {
            "client_id": app.client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    return UserAuthorization(
        url=f"https://github.com/login/oauth/authorize?{query}", state=state, verifier=verifier
    )
