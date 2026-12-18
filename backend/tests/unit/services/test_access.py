from dataclasses import replace

import pytest

from studio.core.config import get_settings
from studio.core.errors import Forbidden, ValidationFailed
from studio.database.base import build_session_factory
from studio.database.tables import (
    Experiment,
    ExperimentEditor,
    Role,
    User,
    Visibility,
)
from studio.models.auth import SignedInUser
from studio.providers.github import GitHubUser
from studio.services import access
from studio.services.access import Action, Subject
from studio.services.auth import sign_in_github

OWNER = SignedInUser(email="owner@example.com", name="Owner", role=Role.MEMBER)
DESIGNATED = SignedInUser(email="caller@example.com", name="Caller", role=Role.MEMBER)
OTHER = SignedInUser(email="other@example.com", name="Other", role=Role.MEMBER)
ADMIN = SignedInUser(email="admin@example.com", name="Admin", role=Role.ADMIN)
LEGACY_ADMIN = SignedInUser(email="boss@example.com", name="Boss", role=Role.OWNER)

VIEWER = SignedInUser(email="owner@example.com", name="Demoted", role=Role.VIEWER)

_ADMINS = {ADMIN.email, LEGACY_ADMIN.email}
# (action, who passes on a Private resource)
PRIVATE = [
    (Action.VIEW, {OWNER.email, DESIGNATED.email} | _ADMINS),
    (Action.VIEW_PRIVATE_RUNS, {OWNER.email, DESIGNATED.email} | _ADMINS),
    (Action.RUN, {OWNER.email, DESIGNATED.email} | _ADMINS),
    (Action.EDIT, {OWNER.email, DESIGNATED.email} | _ADMINS),
    (Action.DELETE_RUN, {OWNER.email, DESIGNATED.email} | _ADMINS),
    (Action.SET_CREDENTIAL, {OWNER.email} | _ADMINS),
    (Action.DELETE, {OWNER.email} | _ADMINS),
    (Action.MANAGE_ACCESS, {OWNER.email} | _ADMINS),
]
EVERYONE = (OWNER, DESIGNATED, OTHER, ADMIN, LEGACY_ADMIN)


async def _subject(session, visibility: Visibility) -> Subject:
    row = Experiment(name="lab", owner=OWNER.email, visibility=visibility)
    session.add(row)
    await session.flush()
    session.add(
        ExperimentEditor(experiment_id=row.id, email=DESIGNATED.email, added_by=OWNER.email)
    )
    await session.flush()
    return access.experiment(row)


@pytest.mark.parametrize(("action", "passes"), PRIVATE)
async def test_who_passes_on_a_private_resource(sqlite_schema, action, passes):
    async with build_session_factory(sqlite_schema)() as session:
        subject = await _subject(session, Visibility.PRIVATE)

        got = {u.email for u in EVERYONE if await access.allowed(session, u, subject, action)}

    assert got == passes


async def test_public_opens_viewing_and_running_to_members(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        subject = replace(await _subject(session, Visibility.PUBLIC), open_run=True)

        got = {action for action in Action if await access.allowed(session, OTHER, subject, action)}

    assert got == {Action.VIEW, Action.RUN}


async def test_a_public_experiment_is_run_only_by_its_owner_editors_and_admins(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        row = Experiment(name="lab", owner=OWNER.email)
        session.add(row)
        await session.flush()
        session.add(ExperimentEditor(experiment_id=row.id, email=DESIGNATED.email, added_by="x"))
        await session.flush()
        subject = access.experiment(row)

        runs = {u.email for u in EVERYONE if await access.allowed(session, u, subject, Action.RUN)}
        sees = await access.allowed(session, OTHER, subject, Action.VIEW)

    assert runs == {OWNER.email, DESIGNATED.email} | _ADMINS
    assert sees


async def test_an_owner_demoted_to_viewer_only_reads(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        subject = await _subject(session, Visibility.PRIVATE)

        got = {
            action for action in Action if await access.allowed(session, VIEWER, subject, action)
        }

    assert got == {Action.VIEW, Action.VIEW_PRIVATE_RUNS}


async def test_require_gives_the_reason_for_the_action(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        subject = await _subject(session, Visibility.PRIVATE)

        await access.require(session, DESIGNATED, subject, Action.EDIT)
        with pytest.raises(Forbidden, match=access.REASONS[Action.DELETE]):
            await access.require(session, DESIGNATED, subject, Action.DELETE)
        with pytest.raises(Forbidden, match="no"):
            await access.require(session, OTHER, subject, Action.EDIT, Forbidden("no"))


@pytest.mark.parametrize("action", list(access.REASONS))
async def test_a_refusal_carries_the_code_of_its_action(sqlite_schema, action):
    """The screen picks the refusal's text by this code."""
    async with build_session_factory(sqlite_schema)() as session:
        subject = await _subject(session, Visibility.PRIVATE)

        with pytest.raises(Forbidden) as refused:
            await access.require(session, OTHER, subject, action)

    assert refused.value.code == access.REASON_CODES[action]


async def test_a_refused_editor_carries_the_email_for_the_screen_text(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        session.add(User(email="reader@example.com", name="Reader", role=Role.VIEWER))
        await session.flush()

        with pytest.raises(ValidationFailed) as refused:
            await access.checked_editors(session, OWNER.email, ["reader@example.com"])

    assert refused.value.code == "editor_is_viewer"
    assert refused.value.params == {"email": "reader@example.com"}


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        (Role.ADMIN, True),
        (Role.OWNER, True),
        (Role.MEMBER, True),
        (Role.VIEWER, False),
        (None, False),
    ],
)
def test_viewers_and_unknown_accounts_cannot_write(role, expected):
    assert access.can_write(role) is expected


@pytest.fixture
def allowed_domain(monkeypatch):
    monkeypatch.setenv("ALLOWED_EMAIL_DOMAIN", "example.com")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def test_editors_take_a_github_account_outside_the_allowed_domain(
    sqlite_schema, allowed_domain
):
    async with build_session_factory(sqlite_schema)() as session:
        github = await sign_in_github(session, GitHubUser(id=41000001, login="octocat"))
        subject = await _subject(session, Visibility.PRIVATE)

        await access.set_editors(session, OWNER, subject, [f" {github.email.upper()} "])
        saved = await access.editors_of(session, ExperimentEditor, [subject.editors[1]])

    assert [e.email for e in saved[subject.editors[1]]] == [github.email]


@pytest.mark.parametrize(
    ("email", "reason"),
    [
        ("never@example.com", "This account has never signed in"),
        (OWNER.email, "The Owner does not need to be added"),
        ("reader@example.com", "A Viewer cannot edit"),
    ],
)
async def test_editors_still_refuse_unknown_accounts_the_owner_and_viewers(
    sqlite_schema, allowed_domain, email, reason
):
    async with build_session_factory(sqlite_schema)() as session:
        session.add(User(email="reader@example.com", name="Reader", role=Role.VIEWER))
        await session.flush()

        with pytest.raises(ValidationFailed, match=reason) as refused:
            await access.checked_editors(session, OWNER.email, [email])

    assert refused.value.status_code == 422
