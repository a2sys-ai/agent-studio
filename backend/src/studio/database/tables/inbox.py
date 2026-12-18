from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Index, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from studio.database.base import Base, naive_utcnow


class InboxItem(Base):
    """One entry in the top bar inbox. Read state lives in InboxSeen, not on the entry."""

    __tablename__ = "inbox_items"
    __table_args__ = (Index("ix_inbox_items_user_created", "user_email", "created_at"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_email: Mapped[str] = mapped_column(String(320))
    status: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    link: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utcnow)


class InboxSeen(Base):
    """When the user last opened the inbox."""

    __tablename__ = "inbox_seen"

    user_email: Mapped[str] = mapped_column(String(320), primary_key=True)
    seen_at: Mapped[datetime] = mapped_column(DateTime)
