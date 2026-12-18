"""Password sign-in"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("sessions_valid_after", sa.DateTime(), nullable=True))
    op.drop_constraint(op.f("ck_users_sign_in_method"), "users", type_="check")
    op.create_check_constraint(
        op.f("ck_users_sign_in_method"),
        "users",
        "sign_in_method IN ('google', 'github', 'password', 'test')",
    )
    op.create_table(
        "password_credentials",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("initial_hash", sa.String(length=255), nullable=True),
        sa.Column("changed_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_password_credentials_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_password_credentials")),
    )
    op.create_table(
        "password_login_attempts",
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("failed_count", sa.Integer(), nullable=False),
        sa.Column("window_start", sa.DateTime(), nullable=False),
        sa.Column("locked_until", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("email", name=op.f("pk_password_login_attempts")),
    )
    op.create_index(
        op.f("ix_password_login_attempts_window_start"),
        "password_login_attempts",
        ["window_start"],
        unique=False,
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("SELECT count(*) FROM users WHERE sign_in_method = 'password'")
    ):
        raise RuntimeError("Cannot downgrade: password accounts exist. Delete them first.")
    op.drop_index(
        op.f("ix_password_login_attempts_window_start"), table_name="password_login_attempts"
    )
    op.drop_table("password_login_attempts")
    op.drop_table("password_credentials")
    op.drop_constraint(op.f("ck_users_sign_in_method"), "users", type_="check")
    op.create_check_constraint(
        op.f("ck_users_sign_in_method"),
        "users",
        "sign_in_method IN ('google', 'github', 'test')",
    )
    op.drop_column("users", "sessions_valid_after")
