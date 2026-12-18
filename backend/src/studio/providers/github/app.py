"""REST calls and webhook signatures as a GitHub App, plus user sign-in (web application flow).

App authentication has two layers: as the App itself (JWT) it finds installations and creates
installation tokens, and with an installation token it reads and writes that installation's
repositories. User sign-in exchanges a code for a user token, uses it once for `GET /user` and
discards it.
"""

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from studio.core.metrics import MeteredAsyncClient, observe_github_rate_limit
from studio.providers.github.repos import API_BASE_URL, GitHubError, GitHubNotFound

OAUTH_BASE_URL = "https://github.com"
SIGNATURE_PREFIX = "sha256="
# GitHub accepts App JWTs that expire at most 10 minutes out. The issue time is set 1 minute back
# to allow for clock drift.
JWT_LIFETIME_SECONDS = 9 * 60
JWT_BACKDATE_SECONDS = 60
PAGE_SIZE = 100
# Header GitHub sends on each response with a fine-grained personal token's expiration time.
TOKEN_EXPIRATION_HEADER = "GitHub-Authentication-Token-Expiration"


class GitHubUnprocessable(GitHubError):
    """422: the request content was refused, such as an existing label. `errors` has GitHub's
    reasons."""

    def __init__(self, path: str, errors: list[dict[str, Any]]) -> None:
        super().__init__(f"HTTP 422 on {path}: {errors}")
        self.errors = errors


class GitHubForbidden(GitHubError):
    """403: the token lacks that permission."""


class GitHubUnauthorized(GitHubError):
    """401: GitHub did not accept the JWT or token (wrong key, expired, revoked)."""


@dataclass(frozen=True, slots=True)
class InstallationToken:
    token: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class Repository:
    id: int
    full_name: str
    installation_id: int


@dataclass(frozen=True, slots=True)
class UserRepository:
    """A repository the token owner can see, with the owner's permissions GitHub reports (true or
    false for `admin`, `maintain`, `push`, `triage`, `pull`)."""

    id: int
    full_name: str
    permissions: dict[str, bool]


@dataclass(frozen=True, slots=True)
class Delivery:
    id: int
    guid: str
    delivered_at: datetime
    status_code: int
    redelivery: bool


@dataclass(frozen=True, slots=True)
class GitHubUser:
    id: int
    login: str
    name: str | None = None
    avatar_url: str | None = None


@dataclass(frozen=True, slots=True)
class GitHubApp:
    id: int
    slug: str
    client_id: str
    # Names of the subscribed webhook events.
    events: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TokenUser:
    """The token owner and the token's expiration GitHub reports (naive UTC), or None if not
    reported."""

    id: int
    login: str
    expires_at: datetime | None


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def app_jwt(app_id: str, private_key_pem: str, now: float | None = None) -> str:
    """RS256 JWT for calls as the App itself."""
    issued = int(now if now is not None else time.time()) - JWT_BACKDATE_SECONDS
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claims = _b64url(
        json.dumps({"iat": issued, "exp": issued + JWT_LIFETIME_SECONDS, "iss": app_id}).encode()
    )
    key = serialization.load_pem_private_key(private_key_pem.encode(), password=None)
    signature = key.sign(f"{header}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{claims}.{_b64url(signature)}"


def signature_matches(secret: str, body: bytes, header: str | None) -> bool:
    """Whether `X-Hub-Signature-256` equals the HMAC of the body with the webhook secret."""
    if not header or not header.startswith(SIGNATURE_PREFIX):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header[len(SIGNATURE_PREFIX) :])


class GitHubAppClient:
    """Calls REST with whichever the caller gives: App JWT, installation token or user token."""

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 10.0,
    ) -> None:
        common = {"transport": transport, "timeout": timeout}
        self._api = MeteredAsyncClient(
            "github",
            base_url=API_BASE_URL,
            headers={"Accept": "application/vnd.github+json"},
            follow_redirects=True,
            **common,
        )
        self._oauth = MeteredAsyncClient(
            "github", base_url=OAUTH_BASE_URL, headers={"Accept": "application/json"}, **common
        )

    async def __aenter__(self) -> "GitHubAppClient":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self._api.aclose()
        await self._oauth.aclose()

    # As the App itself (JWT)

    async def app(self, jwt: str) -> GitHubApp:
        """The App that signed the JWT. GitHubUnauthorized or GitHubNotFound for a wrong key or a
        deleted App."""
        body = await self._call("GET", "/app", jwt)
        return GitHubApp(
            id=_field(body, "id"),
            slug=_field(body, "slug"),
            client_id=_field(body, "client_id"),
            events=tuple(body.get("events") or ()),
        )

    async def hook_url(self, jwt: str) -> str:
        """`url` from `GET /app/hook/config`, or "" when empty."""
        body = await self._call("GET", "/app/hook/config", jwt)
        return body.get("url") or ""

    async def repository_installation(self, jwt: str, repo: str) -> int:
        """The App's installation id for the repository. GitHubNotFound when not installed."""
        body = await self._call("GET", f"/repos/{repo}/installation", jwt)
        return _field(body, "id")

    async def installations(self, jwt: str) -> list[int]:
        ids: list[int] = []
        for page in await self._pages("/app/installations", jwt):
            ids.extend(_field(item, "id") for item in page)
        return ids

    async def create_installation_token(
        self,
        jwt: str,
        installation_id: int,
        *,
        repository_ids: list[int] | None = None,
        permissions: dict[str, str] | None = None,
    ) -> InstallationToken:
        """An installation token, narrowed to the given repositories and permissions."""
        payload: dict[str, Any] = {}
        if repository_ids is not None:
            payload["repository_ids"] = repository_ids
        if permissions is not None:
            payload["permissions"] = permissions
        body = await self._call(
            "POST", f"/app/installations/{installation_id}/access_tokens", jwt, json=payload
        )
        return InstallationToken(
            token=_field(body, "token"),
            expires_at=datetime.fromisoformat(_field(body, "expires_at")),
        )

    async def hook_deliveries(
        self, jwt: str, cursor: str | None = None
    ) -> tuple[list[Delivery], str | None]:
        """One page of the App webhook's delivery log (newest first) and the next page cursor."""
        params: dict[str, Any] = {"per_page": PAGE_SIZE}
        if cursor:
            params["cursor"] = cursor
        response = await self._send("GET", "/app/hook/deliveries", jwt, params=params)
        try:
            items = [
                Delivery(
                    id=item["id"],
                    guid=item["guid"],
                    delivered_at=datetime.fromisoformat(item["delivered_at"]),
                    status_code=item["status_code"],
                    redelivery=item["redelivery"],
                )
                for item in response.json()
            ]
        except (KeyError, TypeError, ValueError) as exc:
            raise GitHubError(f"unexpected deliveries payload: {exc!r}") from exc
        return items, _next_cursor(response.headers.get("link"))

    async def redeliver(self, jwt: str, delivery_id: int) -> None:
        await self._call("POST", f"/app/hook/deliveries/{delivery_id}/attempts", jwt)

    # With an installation token

    async def installation_repositories(self, token: str, installation_id: int) -> list[Repository]:
        repos: list[Repository] = []
        for page in await self._pages("/installation/repositories", token, key="repositories"):
            repos.extend(
                Repository(
                    id=_field(r, "id"),
                    full_name=_field(r, "full_name"),
                    installation_id=installation_id,
                )
                for r in page
            )
        return repos

    async def collaborator_permission(self, token: str, repo: str, login: str) -> tuple[str, str]:
        """(`permission`, `role_name`). `permission` folds triage into read."""
        path = f"/repos/{repo}/collaborators/{login}/permission"
        body = await self._call("GET", path, token)
        return _field(body, "permission"), body.get("role_name") or ""

    async def custom_repository_roles(self, token: str, org: str) -> dict[str, str]:
        """The organization's custom repository role names and their `base_role`."""
        body = await self._call("GET", f"/orgs/{org}/custom-repository-roles", token)
        try:
            return {role["name"]: role["base_role"] for role in body["custom_roles"]}
        except (KeyError, TypeError) as exc:
            raise GitHubError(f"unexpected custom roles payload: {exc!r}") from exc

    async def user(self, token: str, user_id: int) -> GitHubUser:
        body = await self._call("GET", f"/user/{user_id}", token)
        return GitHubUser(id=_field(body, "id"), login=_field(body, "login"))

    async def create_label(
        self, token: str, repo: str, name: str, color: str, description: str
    ) -> bool:
        """Create a label. False if it already exists."""
        try:
            await self._call(
                "POST",
                f"/repos/{repo}/labels",
                token,
                json={"name": name, "color": color, "description": description},
            )
        except GitHubUnprocessable as exc:
            if any(e.get("code") == "already_exists" for e in exc.errors):
                return False
            raise
        return True

    async def create_comment(self, token: str, repo: str, number: int, body: str) -> None:
        await self._call(
            "POST", f"/repos/{repo}/issues/{number}/comments", token, json={"body": body}
        )

    async def pull_request(self, token: str, repo: str, number: int) -> dict[str, Any]:
        return await self._call("GET", f"/repos/{repo}/pulls/{number}", token)

    async def open_pull_requests(self, token: str, repo: str) -> list[dict[str, Any]]:
        pulls: list[dict[str, Any]] = []
        for page in await self._pages(f"/repos/{repo}/pulls", token, params={"state": "open"}):
            pulls.extend(page)
        return pulls

    async def review_comments(
        self, token: str, repo: str, number: int, review_id: int
    ) -> list[dict[str, Any]]:
        comments: list[dict[str, Any]] = []
        for page in await self._pages(
            f"/repos/{repo}/pulls/{number}/reviews/{review_id}/comments", token
        ):
            comments.extend(page)
        return comments

    async def recent_issue_comments(self, token: str, repo: str) -> list[dict[str, Any]]:
        """The 10 most recent issue and PR comments in the repository, newest first."""
        params = {"sort": "created", "direction": "desc", "per_page": 10}
        body = await self._call("GET", f"/repos/{repo}/issues/comments", token, params=params)
        if not isinstance(body, list):
            raise GitHubError(f"unexpected list payload on /repos/{repo}/issues/comments")
        return body

    async def issue_events(self, token: str, repo: str) -> list[dict[str, Any]]:
        """The first page of the repository's issue events."""
        params = {"per_page": PAGE_SIZE}
        body = await self._call("GET", f"/repos/{repo}/issues/events", token, params=params)
        if not isinstance(body, list):
            raise GitHubError(f"unexpected list payload on /repos/{repo}/issues/events")
        return body

    async def failed_jobs(self, token: str, repo: str, run_id: int) -> list[str]:
        """Names of jobs that failed in a workflow run."""
        names: list[str] = []
        for page in await self._pages(
            f"/repos/{repo}/actions/runs/{run_id}/jobs", token, key="jobs"
        ):
            names.extend(j["name"] for j in page if j.get("conclusion") == "failure")
        return names

    # User sign-in

    async def exchange_code(
        self, client_id: str, client_secret: str, code: str, redirect_uri: str, code_verifier: str
    ) -> str:
        """Exchange a web application flow code for a user token. GitHubError when refused."""
        try:
            response = await self._oauth.post(
                "/login/oauth/access_token",
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "code_verifier": code_verifier,
                },
            )
        except httpx.HTTPError as exc:
            raise GitHubError(f"github unreachable: {exc}") from exc
        body = response.json() if response.content else {}
        token = body.get("access_token") if isinstance(body, dict) else None
        if response.status_code != httpx.codes.OK or not token:
            reason = body.get("error") if isinstance(body, dict) else response.status_code
            raise GitHubError(f"code exchange refused: {reason}")
        return token

    async def authenticated_user(self, user_token: str) -> GitHubUser:
        body = await self._call("GET", "/user", user_token)
        return GitHubUser(
            id=_field(body, "id"),
            login=_field(body, "login"),
            name=body.get("name"),
            avatar_url=body.get("avatar_url"),
        )

    async def token_user(self, token: str) -> TokenUser:
        """The token owner and the expiration from the `GitHub-Authentication-Token-Expiration`
        header."""
        response = await self._send("GET", "/user", token)
        body = response.json() if response.content else {}
        return TokenUser(
            id=_field(body, "id"),
            login=_field(body, "login"),
            expires_at=_expiration(response.headers.get(TOKEN_EXPIRATION_HEADER)),
        )

    async def user_repositories(self, token: str) -> list[UserRepository]:
        """`GET /user/repos`. For a personal token, the repositories that token reaches."""
        repos: list[UserRepository] = []
        for page in await self._pages("/user/repos", token):
            repos.extend(
                UserRepository(
                    id=_field(r, "id"),
                    full_name=_field(r, "full_name"),
                    permissions=r.get("permissions") or {},
                )
                for r in page
            )
        return repos

    # Shared

    async def _pages(
        self, path: str, token: str, *, key: str | None = None, params: dict[str, Any] | None = None
    ) -> list[list[dict[str, Any]]]:
        pages: list[list[dict[str, Any]]] = []
        page = 1
        while True:
            response = await self._send(
                "GET", path, token, params={**(params or {}), "per_page": PAGE_SIZE, "page": page}
            )
            body = response.json()
            items = body.get(key, []) if key else body
            if not isinstance(items, list):
                raise GitHubError(f"unexpected list payload on {path}")
            pages.append(items)
            if len(items) < PAGE_SIZE:
                return pages
            page += 1

    async def _call(self, method: str, path: str, token: str, **kwargs: Any) -> Any:
        response = await self._send(method, path, token, **kwargs)
        return response.json() if response.content else {}

    async def _send(self, method: str, path: str, token: str, **kwargs: Any) -> httpx.Response:
        try:
            response = await self._api.request(
                method, path, headers={"Authorization": f"Bearer {token}"}, **kwargs
            )
        except httpx.HTTPError as exc:
            raise GitHubError(f"github unreachable: {exc}") from exc
        observe_github_rate_limit(response.headers)
        status = response.status_code
        if status == httpx.codes.UNAUTHORIZED:
            raise GitHubUnauthorized(f"HTTP 401 on {path}")
        if status == httpx.codes.NOT_FOUND:
            raise GitHubNotFound(path)
        if status == httpx.codes.FORBIDDEN:
            raise GitHubForbidden(path)
        if status == httpx.codes.UNPROCESSABLE_ENTITY:
            errors = response.json().get("errors", []) if response.content else []
            raise GitHubUnprocessable(path, errors if isinstance(errors, list) else [])
        if status >= 300:
            raise GitHubError(f"HTTP {status} on {path}")
        return response


def _field(body: Any, key: str) -> Any:
    try:
        return body[key]
    except (KeyError, TypeError) as exc:
        raise GitHubError(f"unexpected payload, no {key!r}") from exc


def _expiration(value: str | None) -> datetime | None:
    """`2026-12-31 00:00:00 UTC` or `2026-12-31 09:00:00 +0900` to naive UTC."""
    if not value:
        return None
    try:
        parsed = datetime.strptime(value.strip().replace(" UTC", " +0000"), "%Y-%m-%d %H:%M:%S %z")
    except ValueError:
        return None
    return parsed.astimezone(UTC).replace(tzinfo=None)


def _next_cursor(link: str | None) -> str | None:
    """The cursor in the `Link` header's rel="next"."""
    if not link:
        return None
    for part in link.split(","):
        if 'rel="next"' not in part:
            continue
        url = part[part.find("<") + 1 : part.find(">")]
        for pair in httpx.URL(url).params.multi_items():
            if pair[0] == "cursor":
                return pair[1]
    return None
