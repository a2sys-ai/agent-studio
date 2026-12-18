from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from studio.database.base import Base, naive_utcnow


class DeletedAccount(Base):
    """An email whose account an admin deleted.

    A cookie whose email has no users row is otherwise accepted as stored (`_cookie_user`), so
    this row is what signs a deleted user out everywhere. Signing in again creates a new users row,
    and this row no longer applies.
    """

    __tablename__ = "deleted_accounts"

    email: Mapped[str] = mapped_column(String(320), primary_key=True)
    deleted_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utcnow)
