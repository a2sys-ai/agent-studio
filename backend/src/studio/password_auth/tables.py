from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from studio.database.base import Base, naive_utcnow


class PasswordCredential(Base):
    __tablename__ = "password_credentials"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    password_hash: Mapped[str] = mapped_column(String(255))
    # Hash of the `INITIAL_ADMIN_PASSWORD` applied last; startup reapplies the setting only when it
    # no longer matches. Null for accounts not created from the setting.
    initial_hash: Mapped[str | None] = mapped_column(String(255), default=None)
    changed_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utcnow)


class PasswordLoginAttempt(Base):
    """Failed sign-ins per normalized email, including emails without password accounts, so
    locking cannot reveal whether an account exists."""

    __tablename__ = "password_login_attempts"

    email: Mapped[str] = mapped_column(String(320), primary_key=True)
    failed_count: Mapped[int] = mapped_column(Integer, default=0)
    window_start: Mapped[datetime] = mapped_column(DateTime, index=True)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime, default=None)
