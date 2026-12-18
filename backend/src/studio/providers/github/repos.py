from base64 import b64decode
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote

import httpx

from studio.core.metrics import MeteredAsyncClient, observe_github_rate_limit

API_BASE_URL = "https://api.github.com"

# How the contents API wraps the body. Files over 1 MB come back as "none".
CONTENTS_ENCODING = "base64"

# Fills the registration form's branch select, so one page is enough. More than GitHub's default
# (30), but anything beyond is not a list this screen handles.
BRANCH_PAGE_SIZE = 100

# Version history in Agent info. The screen shows only recent ones.
COMMIT_PAGE_SIZE = 20
# Most files the compare API returns in one response (GitHub REST docs, "Compare two commits").
COMPARE_FILES_LIMIT = 300


class GitHubError(Exception):
    """GitHub refused, or the response was not what we expected."""


class GitHubNotFound(GitHubError):
    """The repo or branch does not exist. A private repo the token cannot access is a 404 too."""


class GitHubRateLimitedWithoutToken(GitHubError):
    """A client without a token used up the hourly limit GitHub gives its IP address."""


@dataclass(frozen=True, slots=True)
class GitHubCommit:
    sha: str
    message: str
    committed_at: datetime


def _first_line(message: str) -> str:
    return message.splitlines()[0] if message else ""


def _commit_of(item: dict) -> GitHubCommit:
    """Commit lists and compare's `base_commit` share a shape, so one place maps both."""
    return GitHubCommit(
        sha=item["sha"],
        # First line only; the list screen draws one line.
        message=_first_line(item["commit"]["message"]),
        committed_at=datetime.fromisoformat(item["commit"]["committer"]["date"]),
    )


class GitHubClient:
    """Repo existence checks and branch and commit lookups. The only write is a branch
    fast-forward (fast_forward)."""

    def __init__(
        self,
        *,
        token: str | None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 10.0,
    ) -> None:
        headers = {"Accept": "application/vnd.github+json"}
        # Public repos work without a token. Private repos come back as 404.
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._has_token = bool(token)
        self._http = MeteredAsyncClient(
            "github",
            base_url=API_BASE_URL,
            headers=headers,
            transport=transport,
            timeout=timeout,
            # GitHub answers a renamed repo with a 301. Without following it, a healthy repo would
            # look like a 502.
            follow_redirects=True,
        )

    async def __aenter__(self) -> "GitHubClient":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def list_branches(self, repo: str) -> list[str]:
        """Branch names of the repo. GitHubNotFound when the repo is missing or not visible."""
        body = await self._get(f"/repos/{repo}/branches", params={"per_page": BRANCH_PAGE_SIZE})
        try:
            return [branch["name"] for branch in body]
        except (KeyError, TypeError) as exc:
            # A malformed 200 is also on GitHub's side, so it must be a 502, not a 500.
            raise GitHubError(f"unexpected branches payload: {exc!r}") from exc

    async def branch_exists(self, repo: str, branch: str) -> bool:
        """Registration check. Not judged by list membership, because of pagination."""
        try:
            # Characters like '#' are legal in git refs, so the branch is encoded as one segment.
            await self._get(f"/repos/{repo}/branches/{quote(branch, safe='')}")
        except GitHubNotFound:
            return False
        return True

    async def commit_exists(self, repo: str, sha: str) -> bool:
        """Whether the sha exists in this repo. False also when the repo is not visible.

        The contents API returns the same 404 for a missing file and a missing repo or commit, so
        telling them apart needs this separate question. The commit counterpart of `branch_exists`.
        """
        try:
            await self._get(f"/repos/{repo}/commits/{sha}")
        except GitHubNotFound:
            return False
        return True

    async def resolve_commit(self, repo: str, ref: str) -> str:
        """The 40-character sha of the commit a ref (branch, tag or sha) points to. GitHubNotFound
        when missing."""
        body = await self._get(f"/repos/{repo}/commits/{quote(ref, safe='')}")
        try:
            return body["sha"]
        except (KeyError, TypeError) as exc:
            raise GitHubError(f"unexpected commit payload: {exc!r}") from exc

    async def list_commits(self, repo: str, branch: str, *, page: int = 1) -> list[GitHubCommit]:
        """`COMMIT_PAGE_SIZE` commits on the branch, newest first; higher `page` goes older."""
        body = await self._get(
            f"/repos/{repo}/commits",
            params={"sha": branch, "per_page": COMMIT_PAGE_SIZE, "page": page},
        )
        try:
            return [_commit_of(item) for item in body]
        except (KeyError, TypeError, ValueError) as exc:
            raise GitHubError(f"unexpected commits payload: {exc!r}") from exc

    async def commit_on_branch(self, repo: str, branch: str, sha: str) -> GitHubCommit | None:
        """The commit if reachable from the branch, else None. GitHubNotFound for an unknown sha.

        The `{sha}...{branch}` order makes the response's `base_commit` carry that sha's message.
        """
        body = await self._get(f"/repos/{repo}/compare/{sha}...{quote(branch, safe='')}")
        try:
            # Commits only on the base side. 0 means the sha's history is inside the branch.
            if body["behind_by"] != 0:
                return None
            return _commit_of(body["base_commit"])
        except (KeyError, TypeError, ValueError) as exc:
            raise GitHubError(f"unexpected compare payload: {exc!r}") from exc

    async def changed_paths(self, repo: str, base: str, head: str) -> list[str]:
        """Paths changed from the commits' merge base to head. GitHubNotFound for an unknown sha.

        GitHub returns at most COMPARE_FILES_LIMIT files per response. Hitting that many means the
        list may be cut, so it raises GitHubError.
        """
        body = await self._get(f"/repos/{repo}/compare/{base}...{head}")
        try:
            paths = [item["filename"] for item in body.get("files") or []]
        except (KeyError, TypeError) as exc:
            raise GitHubError(f"unexpected compare payload: {exc!r}") from exc
        if len(paths) >= COMPARE_FILES_LIMIT:
            raise GitHubError(f"{base}...{head} changes too many files to list")
        return paths

    async def read_file(self, repo: str, path: str, ref: str) -> str:
        """The file's content at that commit. GitHubNotFound when missing.

        Uses the contents API rather than raw.githubusercontent.com, so private repos follow the
        same rules through this client's token and base_url and errors map in one place.
        """
        # Keep the '/' in the path; GitHub reads it as segments.
        body = await self._get(f"/repos/{repo}/contents/{quote(path)}", params={"ref": ref})
        try:
            if body["encoding"] != CONTENTS_ENCODING:
                # Files over 1 MB arrive like this: a 200 with no content, so it is caught here.
                raise GitHubError(f"{path} came back as {body['encoding']!r}, not base64")
            return b64decode(body["content"]).decode()
        except (KeyError, TypeError, ValueError) as exc:
            raise GitHubError(f"unexpected contents payload: {exc!r}") from exc

    async def latest_release(self, repo: str) -> str:
        """The tag of the latest release. GitHub excludes drafts and pre-releases. GitHubNotFound
        when there are no releases."""
        body = await self._get(f"/repos/{repo}/releases/latest")
        try:
            return body["tag_name"]
        except (KeyError, TypeError) as exc:
            raise GitHubError(f"unexpected release payload: {exc!r}") from exc

    async def fast_forward(self, repo: str, branch: str, sha: str) -> None:
        """Move the branch to sha.

        GitHub refuses unless it is a fast-forward (sha descends from the current head).
        """
        try:
            # A ref path, so the branch's '/' stays and only characters like '#' and '%' are
            # encoded.
            response = await self._http.patch(
                f"/repos/{repo}/git/refs/heads/{quote(branch)}", json={"sha": sha, "force": False}
            )
        except httpx.HTTPError as exc:
            raise GitHubError(f"github unreachable: {exc}") from exc
        observe_github_rate_limit(response.headers)
        if response.status_code != httpx.codes.OK:
            raise GitHubError(f"HTTP {response.status_code} moving {branch}: {response.text[:300]}")

    async def _get(self, path: str, params: dict[str, object] | None = None):
        try:
            response = await self._http.get(path, params=params)
        except httpx.HTTPError as exc:
            raise GitHubError(f"github unreachable: {exc}") from exc

        observe_github_rate_limit(response.headers)
        if response.status_code == httpx.codes.NOT_FOUND:
            raise GitHubNotFound(path)
        if not self._has_token and _rate_limited(response):
            raise GitHubRateLimitedWithoutToken(path)
        if response.status_code != httpx.codes.OK:
            raise GitHubError(f"HTTP {response.status_code} on {path}")
        return response.json()


def _rate_limited(response: httpx.Response) -> bool:
    """GitHub answers 403 or 429 with no requests remaining once the hourly limit is used up."""
    return (
        response.status_code in (httpx.codes.FORBIDDEN, httpx.codes.TOO_MANY_REQUESTS)
        and response.headers.get("x-ratelimit-remaining") == "0"
    )
