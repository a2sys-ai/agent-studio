from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from studio.database.base import Base, naive_utcnow


class ApiToken(Base):
    """A personal API token created by a user. The plaintext is not stored."""

    __tablename__ = "api_tokens"
    __table_args__ = (UniqueConstraint("user_email", "name"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_email: Mapped[str] = mapped_column(String(320), index=True)
    name: Mapped[str] = mapped_column(String(100))
    # sha256 hex of the plaintext. A request's token is hashed the same way and compared.
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    # Last 4 characters of the plaintext, the only hint the screen has to tell tokens apart.
    hint: Mapped[str] = mapped_column(String(4))
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
