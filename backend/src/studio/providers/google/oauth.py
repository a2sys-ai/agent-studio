from dataclasses import dataclass
from urllib.parse import urlencode

import httpx

from studio.core.metrics import MeteredAsyncClient

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://www.googleapis.com/oauth2/v3/userinfo"

SCOPES = ("openid", "email", "profile")


class GoogleAuthError(Exception):
    """Google refused, or the response was not what we expected."""


@dataclass(frozen=True, slots=True)
class GoogleProfile:
    email: str
    # OpenID sub, the account id that stays the same when the email changes.
    subject: str
    email_verified: bool
    name: str
    picture_url: str | None
    # The domain for a Workspace account, None for a personal account. email_verified alone cannot
    # exclude personal accounts registered with a group or alias address.
    hosted_domain: str | None = None


@dataclass(frozen=True, slots=True)
class GoogleGrant:
    profile: GoogleProfile
    # The user can turn off some scopes on the consent screen, so this may differ from the request.
    scopes: tuple[str, ...]


def authorization_url(
    *,
    client_id: str,
    redirect_uri: str,
    state: str,
    hosted_domain: str | None = None,
) -> str:
    """The Google URL to send the user to.

    `hd` only narrows the account chooser to the organization's domain. It can be bypassed, so the
    server must check the email it gets back.
    """
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "state": state,
        # Lets someone switching accounts avoid being stuck in the previous one.
        "prompt": "select_account",
    }
    if hosted_domain:
        params["hd"] = hosted_domain
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


class GoogleClient:
    """Exchanges a code for a profile.

    The id_token is not verified. userinfo is called with the access token received directly from
    the token endpoint over TLS, so there is no reason to check the JWT signature, and not
    hand-writing verification code is safer.
    """

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._http = MeteredAsyncClient("google_oauth", transport=transport, timeout=timeout)

    async def __aenter__(self) -> "GoogleClient":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def exchange_code(self, *, code: str, redirect_uri: str) -> GoogleGrant:
        body = await self._request_token(
            {"code": code, "redirect_uri": redirect_uri, "grant_type": "authorization_code"}
        )
        profile = await self._fetch_userinfo(_access_token(body))
        return GoogleGrant(
            profile=profile,
            scopes=tuple(str(body.get("scope", "")).split()),
        )

    async def _request_token(self, data: dict[str, str]) -> dict:
        response = await self._http.post(
            TOKEN_URL,
            data={**data, "client_id": self._client_id, "client_secret": self._client_secret},
        )
        if response.status_code != httpx.codes.OK:
            raise GoogleAuthError(_reason(response))
        return response.json()

    async def _fetch_userinfo(self, access_token: str) -> GoogleProfile:
        response = await self._http.get(
            USERINFO_URL, headers={"Authorization": f"Bearer {access_token}"}
        )
        if response.status_code != httpx.codes.OK:
            raise GoogleAuthError(_reason(response))

        body = response.json()
        email = body.get("email")
        if not email:
            raise GoogleAuthError("userinfo carried no email")
        subject = body.get("sub")
        if not subject:
            raise GoogleAuthError("userinfo carried no sub")

        return GoogleProfile(
            email=email,
            subject=subject,
            email_verified=bool(body.get("email_verified")),
            name=body.get("name") or email,
            picture_url=body.get("picture"),
            hosted_domain=body.get("hd"),
        )


def _access_token(body: dict) -> str:
    token = body.get("access_token")
    if not token:
        raise GoogleAuthError("token response carried no access_token")
    return token


def _reason(response: httpx.Response) -> str:
    # The body may not be JSON; then only the status code is kept.
    try:
        body = response.json()
    except ValueError:
        return f"HTTP {response.status_code}"
    detail = body.get("error_description") or body.get("error") or body
    return f"HTTP {response.status_code}: {detail}"
