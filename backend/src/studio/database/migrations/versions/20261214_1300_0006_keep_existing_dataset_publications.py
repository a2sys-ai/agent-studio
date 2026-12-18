"""Keep existing dataset publications"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # A database with users or marks is an existing installation; its publications stay as they are.
    # A new one has neither yet: the server creates the first account after migrating.
    op.execute(
        "INSERT INTO install_marks (name, created_at) "
        "SELECT 'default_dataset_publications', now() AT TIME ZONE 'utc' "
        "WHERE EXISTS (SELECT 1 FROM users) OR EXISTS (SELECT 1 FROM install_marks) "
        "ON CONFLICT (name) DO NOTHING"
    )


def downgrade() -> None:
    # The mark is harmless at 0005, and deleting it would publish defaults again on upgrade.
    pass
