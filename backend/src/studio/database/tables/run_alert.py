import enum
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Enum, ForeignKey, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from studio.database.base import Base, naive_utcnow


class AlertReason(enum.Enum):
    """Why a run cannot make progress.
    The three key problems share values with `KeyProblem` in `models/analysis.py`."""

    KEY_BUDGET = "key_budget"
    USER_BUDGET = "user_budget"
    KEY_EXPIRED = "key_expired"
    INFRA = "infra"


class RunAlert(Base):
    """A record of alerting one run for one reason.
    It is inserted before sending, and only the pod whose insert succeeds sends. The unique
    constraint stops every replica from sending the same alert."""

    __tablename__ = "run_alerts"
    __table_args__ = (UniqueConstraint("run_id", "reason", name="uq_run_alerts_run_reason"),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("runs.id", ondelete="CASCADE"), index=True
    )
    # See the role comment in tables/user.py for the three Enum arguments.
    reason: Mapped[AlertReason] = mapped_column(
        Enum(
            AlertReason,
            name="alert_reason",
            native_enum=False,
            create_constraint=True,
            values_callable=lambda e: [m.value for m in e],
        )
    )
    # Submitter. Kept here, not reached through the run row, as the key for grouping one person's
    # alerts by reason.
    user_email: Mapped[str] = mapped_column(String(320), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utcnow)
    # When the alert was sent. Empty for rows skipped for having no recipient or a grouped reason.
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
