from base64 import b64encode

import httpx
import pytest

from studio.providers.github import (
    GitHubClient,
    GitHubError,
    GitHubNotFound,
    GitHubRateLimitedWithoutToken,
)

BRANCHES = [{"name": "main"}, {"name": "exp/compaction"}]

SHA = "a1b2c3d4" * 5

COMMITS = [
    {
        "sha": "3f9a1c2aaaa",
        "commit": {
            "message": "loop-until-done 스텝 상한 조정\n\n본문은 버린다.",
            "committer": {"date": "2026-08-01T10:20:00Z"},
        },
    }
]


def _client(handler) -> GitHubClient:
    return GitHubClient(token="t-1", transport=httpx.MockTransport(handler))


def _contents(body: str) -> httpx.Response:
    """The contents API wraps the body in base64."""
    return httpx.Response(
        200, json={"encoding": "base64", "content": b64encode(body.encode()).decode()}
    )


async def test_list_branches_returns_names():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/example-org/agent-prototype/branches"
        assert request.headers["Authorization"] == "Bearer t-1"
        return httpx.Response(200, json=BRANCHES)

    async with _client(handler) as github:
        names = await github.list_branches("example-org/agent-prototype")

    assert names == ["main", "exp/compaction"]


async def test_read_file_decodes_the_contents_api_base64():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/laude-institute/terminal-bench-2/contents/fix-git/README"
        assert request.url.params["ref"] == "69671fb"
        # The body comes with line breaks mixed in.
        return httpx.Response(200, json={"encoding": "base64", "content": "aGVsbG8g\nd29ybGQ=\n"})

    async with _client(handler) as github:
        body = await github.read_file(
            "laude-institute/terminal-bench-2", "fix-git/README", "69671fb"
        )

    assert body == "hello world"


async def test_read_file_follows_the_redirect_a_renamed_repo_leaves():
    """For a renamed repo, GitHub answers 301 with an address by numeric id."""
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path.startswith("/repos/"):
            return httpx.Response(
                301,
                headers={"location": "https://api.github.com/repositories/1063848495/contents/x"},
            )
        return _contents("moved")

    async with _client(handler) as github:
        assert await github.read_file("laude-institute/terminal-bench-2", "x", "69671fb") == "moved"

    assert seen[-1] == "/repositories/1063848495/contents/x"


async def test_read_file_rejects_an_encoding_it_cannot_decode():
    def handler(_request: httpx.Request) -> httpx.Response:
        # Files over 1MB come with empty content and encoding none.
        return httpx.Response(200, json={"encoding": "none", "content": ""})

    async with _client(handler) as github:
        with pytest.raises(GitHubError):
            await github.read_file("o/r", "big.json", "abc1234")


async def test_token_is_optional():
    def handler(request: httpx.Request) -> httpx.Response:
        assert "Authorization" not in request.headers
        return httpx.Response(200, json=[])

    async with GitHubClient(token=None, transport=httpx.MockTransport(handler)) as github:
        assert await github.list_branches("o/r") == []


async def test_missing_repo_raises_not_found():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "Not Found"})

    async with _client(handler) as github:
        with pytest.raises(GitHubNotFound):
            await github.list_branches("o/none")


async def test_branch_exists_maps_status_to_bool():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/branches/main"):
            return httpx.Response(200, json={"name": "main"})
        return httpx.Response(404, json={"message": "Not Found"})

    async with _client(handler) as github:
        assert await github.branch_exists("o/r", "main") is True
        assert await github.branch_exists("o/r", "gone") is False


async def test_branch_path_is_percent_encoded():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={"name": "fix#123"})

    async with _client(handler) as github:
        assert await github.branch_exists("o/r", "fix#123") is True

    # If '#' were read as a fragment, the path would be cut to /branches/fix.
    assert seen == ["https://api.github.com/repos/o/r/branches/fix%23123"]


async def test_fast_forward_encodes_the_branch_but_keeps_its_slashes():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={})

    async with _client(handler) as github:
        await github.fast_forward("o/r", "feature/fix#1", SHA)

    assert seen == ["https://api.github.com/repos/o/r/git/refs/heads/feature/fix%231"]


async def test_list_commits_keeps_the_first_message_line():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["sha"] == "main"
        return httpx.Response(200, json=COMMITS)

    async with _client(handler) as github:
        commits = await github.list_commits("o/r", "main")

    assert len(commits) == 1
    assert commits[0].sha == "3f9a1c2aaaa"
    assert commits[0].message == "loop-until-done 스텝 상한 조정"
    assert commits[0].committed_at.year == 2026


def _compare(behind_by: int) -> httpx.Response:
    """One `{sha}...{branch}` comparison. base is the asked commit, so its message comes back."""
    return httpx.Response(
        200,
        json={
            "status": "ahead" if behind_by == 0 else "diverged",
            "behind_by": behind_by,
            "base_commit": {
                "sha": SHA,
                "commit": {
                    "message": "scope guidance to Solar requests\n\n본문은 버린다.",
                    "committer": {"date": "2026-09-06T05:09:08Z"},
                },
            },
        },
    )


async def test_commit_on_branch_takes_a_commit_the_branch_reaches():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return _compare(behind_by=0)

    async with _client(handler) as github:
        commit = await github.commit_on_branch("o/r", "feature/#5-easy-eval", SHA)

    # A reversed order would make base the branch head and return another commit's message. A raw
    # '/' or '#' would cut the path or read as a fragment and break the compare separator.
    assert seen == [f"https://api.github.com/repos/o/r/compare/{SHA}...feature%2F%235-easy-eval"]
    assert commit is not None
    assert commit.sha == SHA
    assert commit.message == "scope guidance to Solar requests"


async def test_commit_on_branch_refuses_a_commit_the_branch_does_not_reach():
    async with _client(lambda _request: _compare(behind_by=1)) as github:
        assert await github.commit_on_branch("o/r", "main", SHA) is None


async def test_commit_on_branch_raises_not_found_for_an_unknown_sha():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "Not Found"})

    async with _client(handler) as github:
        with pytest.raises(GitHubNotFound):
            await github.commit_on_branch("o/r", "main", SHA)


async def test_a_malformed_payload_raises_github_error():
    def handler(_request: httpx.Request) -> httpx.Response:
        # A 200 without committer. A malformed shape must still surface as GitHubError.
        return httpx.Response(200, json=[{"sha": "x", "commit": {"message": "m"}}])

    async with _client(handler) as github:
        with pytest.raises(GitHubError):
            await github.list_commits("o/r", "main")


async def test_server_error_raises_github_error():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"message": "boom"})

    async with _client(handler) as github:
        with pytest.raises(GitHubError):
            await github.list_branches("o/r")


async def test_a_403_without_a_token_that_is_not_the_rate_limit_is_a_plain_github_error():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, headers={"x-ratelimit-remaining": "41"}, json={})

    async with GitHubClient(token=None, transport=httpx.MockTransport(handler)) as github:
        with pytest.raises(GitHubError) as raised:
            await github.list_branches("o/r")
    assert not isinstance(raised.value, GitHubRateLimitedWithoutToken)


async def test_latest_release_returns_the_tag_name():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/NousResearch/hermes-agent/releases/latest"
        return httpx.Response(200, json={"tag_name": "v0.23.1", "draft": False})

    async with _client(handler) as github:
        tag = await github.latest_release("NousResearch/hermes-agent")

    assert tag == "v0.23.1"


async def test_latest_release_of_a_repo_without_releases_is_not_found():
    async with _client(lambda _: httpx.Response(404, json={})) as github:
        with pytest.raises(GitHubNotFound):
            await github.latest_release("NousResearch/hermes-agent")


async def test_latest_release_with_an_unexpected_payload_is_a_github_error():
    async with _client(lambda _: httpx.Response(200, json={"name": "x"})) as github:
        with pytest.raises(GitHubError):
            await github.latest_release("NousResearch/hermes-agent")
