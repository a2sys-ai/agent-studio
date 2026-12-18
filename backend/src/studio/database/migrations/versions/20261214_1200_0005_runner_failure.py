"""Runner failure kept on the run"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("runs", sa.Column("runner_pod_log", sa.Text(), nullable=True))
    op.add_column("runs", sa.Column("runner_exit_reason", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("runs", "runner_exit_reason")
    op.drop_column("runs", "runner_pod_log")
