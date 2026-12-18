from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from studio.database.base import Base, naive_utcnow


class ApiKey(Base):
    """One user's API key for one provider. The plaintext is not stored."""

    __tablename__ = "api_keys"
    __table_args__ = (UniqueConstraint("user_email", "provider"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    # Owner. The cookie identity does not require a users row (deps.SignedInUser), so this is an
    # email rather than an FK, as with agents.creator.
    user_email: Mapped[str] = mapped_column(String(320), index=True)
    # A user-entered name, not a fixed list; PROVIDER_PATTERN in the API layer checks its format.
    # It means the LLM provider an experiment calls, unrelated to the providers/ package of
    # external service adapters.
    provider: Mapped[str] = mapped_column(String(50))
    # Empty means the provider's official endpoint. Set only for an OpenAI-compatible proxy.
    base_url: Mapped[str | None] = mapped_column(String(500), default=None)
    # Fernet ciphertext, never included in any API response. A 500-character plaintext exceeds
    # 700 characters once encrypted, so the length is not fixed.
    key_ciphertext: Mapped[str] = mapped_column(Text)
    # Last 4 characters of the plaintext, the only hint the screen has to tell write-only keys
    # apart.
    key_hint: Mapped[str] = mapped_column(String(4))
    # Email of the Claude account that issued the key (user input). Used only for anthropic keys
    # that go to the official address; the runner sends it as Claude Code telemetry's `enduser.id`.
    account_email: Mapped[str | None] = mapped_column(String(320), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=naive_utcnow, onupdate=naive_utcnow
    )
