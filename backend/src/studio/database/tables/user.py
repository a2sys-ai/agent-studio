import enum
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    String,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column

from studio.database.base import Base, naive_utcnow


class Role(enum.Enum):
    """User role."""

    OWNER = "owner"
    ADMIN = "admin"
    MEMBER = "member"
    VIEWER = "viewer"

    @property
    def is_admin(self) -> bool:
        """`owner` is the old value of `admin`."""
        return self in (Role.OWNER, Role.ADMIN)


class User(Base):
    """One row per sign-in account. Other tables refer to users by email.
    Sign-in looks up `(sign_in_method, account_id)`, so the row survives email or login changes."""

    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("sign_in_method", "account_id"),
        CheckConstraint(
            "sign_in_method IN ('google', 'github', 'password', 'test')", name="sign_in_method"
        ),
        CheckConstraint(
            "sign_in_method <> 'github' OR account_id IS NOT NULL", name="github_account_id"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(200))
    picture_url: Mapped[str | None] = mapped_column(String(500), default=None)
    # native_enum=False: a Postgres enum TYPE survives drop_table and breaks re-applying migrations.
    # create_constraint adds the CHECK that stops unknown names from locking users out, and
    # values_callable stores values (owner) rather than member names (OWNER).
    role: Mapped[Role] = mapped_column(
        Enum(
            Role,
            name="user_role",
            native_enum=False,
            create_constraint=True,
            values_callable=lambda e: [m.value for m in e],
        ),
        default=Role.MEMBER,
    )
    # Not read by any code.
    dataset_admin: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # Execution cluster name set by an admin. Null means the deployment's default cluster.
    cluster: Mapped[str | None] = mapped_column(String(200), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    # Rows created without this column get the DB default, google. A GitHub user's account_id is
    # then empty, and the next sign-in corrects it to github.
    sign_in_method: Mapped[str] = mapped_column(
        String(20), default="google", server_default="google"
    )
    # Google sub or GitHub numeric id. Google fills it on the first sign-in after migration.
    account_id: Mapped[str | None] = mapped_column(String(255), default=None)
    # GitHub login shown on screen. Empty for Google, which shows the email instead.
    account_name: Mapped[str | None] = mapped_column(String(320), default=None)
    # A cookie issued before this moment is refused. Set when a password account's credentials are
    # reset, so a stolen cookie does not outlive the password.
    sessions_valid_after: Mapped[datetime | None] = mapped_column(DateTime, default=None)
