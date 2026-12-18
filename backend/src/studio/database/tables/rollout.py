"""Tables for rollout records."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from studio.database.base import Base, naive_utcnow

_JSON = JSONB().with_variant(JSON(), "sqlite")


class RolloutStatus(enum.Enum):
    """Forked rollouts start queued and the runner moves them on; registered runs are completed."""

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class Rollout(Base):
    """One rollout: a run of one harness with one model in one environment, start to finish."""

    __tablename__ = "rollouts"
    __table_args__ = (UniqueConstraint("created_by", "idempotency_key"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # Lineage, set only for forks. The fork point is (ATIF part, step id) in the original rollout.
    forked_from_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("rollouts.id"), default=None, index=True
    )
    forked_from_part: Mapped[int | None] = mapped_column(Integer, default=None)
    forked_from_step_id: Mapped[int | None] = mapped_column(Integer, default=None)
    # Harness name (ATIF `agent.name`, the key in the harness module list) and model.
    harness: Mapped[str] = mapped_column(String(100))
    model: Mapped[str] = mapped_column(String(200))
    # Chosen by the runner; for forks it exists only once they finish.
    record_uri: Mapped[str | None] = mapped_column(String(500), default=None)
    status: Mapped[RolloutStatus] = mapped_column(
        Enum(
            RolloutStatus,
            name="rollout_status",
            native_enum=False,
            create_constraint=True,
            values_callable=lambda e: [m.value for m in e],
        )
    )
    # The edit kind is a column to filter without querying inside JSON.
    spec: Mapped[dict[str, Any] | None] = mapped_column(_JSON, default=None)
    edit_kind: Mapped[str | None] = mapped_column(String(200), default=None, index=True)
    # The mismatch count is a column for filtering and sorting.
    replay_status: Mapped[str | None] = mapped_column(String(20), default=None)
    mismatch_count: Mapped[int | None] = mapped_column(Integer, default=None)
    mismatches: Mapped[list[dict[str, Any]] | None] = mapped_column(_JSON, default=None)
    # List of `rollout_records.TemplateDifference`; empty means identical, None nothing to compare.
    template_differences: Mapped[list[dict[str, Any]] | None] = mapped_column(_JSON, default=None)
    failure_kind: Mapped[str | None] = mapped_column(String(20), default=None)
    failure_message: Mapped[str | None] = mapped_column(Text, default=None)
    # The verifier's score; None when not verified (yet).
    reward: Mapped[float | None] = mapped_column(Float, default=None)
    # Caller-defined labels (a string map); this layer does not interpret them.
    labels: Mapped[dict[str, str]] = mapped_column(_JSON, default=dict)
    created_by: Mapped[str] = mapped_column(String(320))
    idempotency_key: Mapped[str | None] = mapped_column(String(200), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
