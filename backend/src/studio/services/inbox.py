from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.database.base import naive_utcnow
from studio.database.tables.inbox import InboxItem, InboxSeen
from studio.models.inbox import InboxItemRead, InboxRead, InboxStatus


async def record(
    session: AsyncSession,
    *,
    user_email: str,
    status: InboxStatus,
    title: str,
    body: str,
    link: str,
) -> None:
    session.add(InboxItem(user_email=user_email, status=status, title=title, body=body, link=link))
    await session.flush()


async def read_inbox(session: AsyncSession, user_email: str, limit: int = 20) -> InboxRead:
    rows = await session.scalars(
        select(InboxItem)
        .where(InboxItem.user_email == user_email)
        .order_by(InboxItem.created_at.desc())
        .limit(limit)
    )
    seen_at = await session.scalar(
        select(InboxSeen.seen_at).where(InboxSeen.user_email == user_email)
    )
    unread_query = select(func.count()).where(InboxItem.user_email == user_email)
    if seen_at is not None:
        unread_query = unread_query.where(InboxItem.created_at > seen_at)
    unread = await session.scalar(unread_query)
    return InboxRead(items=[InboxItemRead.model_validate(row) for row in rows], unread=unread or 0)


async def mark_seen(session: AsyncSession, user_email: str) -> None:
    row = await session.get(InboxSeen, user_email)
    if row is None:
        session.add(InboxSeen(user_email=user_email, seen_at=naive_utcnow()))
    else:
        row.seen_at = naive_utcnow()
    await session.flush()
