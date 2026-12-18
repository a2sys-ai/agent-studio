from datetime import timedelta

from studio.database.base import build_session_factory, naive_utcnow
from studio.database.tables.inbox import InboxItem, InboxSeen
from studio.services.inbox import mark_seen, read_inbox, record

USER = "user@example.com"


def _item(email, created_at, title="t"):
    return InboxItem(
        user_email=email, status="failed", title=title, body="b", link="/x", created_at=created_at
    )


async def test_record_and_read(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        await record(
            session,
            user_email=USER,
            status="stuck",
            title="router-lab",
            body="slimwise-p50 실행이 멈췄습니다.",
            link="/experiments/e1/runs/v1/repeats/r1",
        )
        inbox = await read_inbox(session, USER)

    assert [(i.status, i.title) for i in inbox.items] == [("stuck", "router-lab")]
    assert inbox.unread == 1


async def test_mark_seen_resets_unread(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        await record(session, user_email=USER, status="stuck", title="a", body="b", link="/x")
        await mark_seen(session, USER)
        inbox = await read_inbox(session, USER)

    assert len(inbox.items) == 1
    assert inbox.unread == 0


async def test_empty_inbox(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        inbox = await read_inbox(session, "nobody@example.com")

    assert inbox.items == []
    assert inbox.unread == 0


async def test_unread_counts_items_after_seen(sqlite_schema):
    seen = naive_utcnow()
    async with build_session_factory(sqlite_schema)() as session:
        session.add(InboxSeen(user_email=USER, seen_at=seen))
        session.add(_item(USER, seen - timedelta(seconds=1)))
        session.add(_item(USER, seen + timedelta(seconds=1)))
        await session.flush()
        inbox = await read_inbox(session, USER)

    assert len(inbox.items) == 2
    assert inbox.unread == 1


async def test_other_user_items_hidden(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        await record(
            session, user_email="other@example.com", status="failed", title="o", body="b", link="/x"
        )
        inbox = await read_inbox(session, USER)

    assert inbox.items == []
    assert inbox.unread == 0


async def test_limit_newest_first(sqlite_schema):
    base = naive_utcnow()
    async with build_session_factory(sqlite_schema)() as session:
        for n in range(25):
            session.add(_item(USER, base + timedelta(seconds=n), title=f"n{n}"))
        await session.flush()
        inbox = await read_inbox(session, USER)

    assert len(inbox.items) == 20
    assert inbox.items[0].title == "n24"
    assert inbox.items[-1].title == "n5"
    assert inbox.unread == 25
