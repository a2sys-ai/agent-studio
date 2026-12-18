import enum
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Index, String, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from studio.database.base import Base, naive_utcnow


class Visibility(enum.Enum):
    PRIVATE = "private"
    PUBLIC = "public"


VISIBILITY_COLUMN = Enum(
    Visibility,
    name="workflow_visibility",
    native_enum=False,
    create_constraint=True,
    values_callable=lambda e: [m.value for m in e],
)


class Experiment(Base):
    """One benchmark experiment, owning Run groups and comparison reports. Agents attach through
    `ExperimentAgent`, and one agent can be shared by several experiments."""

    __tablename__ = "experiments"
    # Names are unique case-insensitively, since the list and header refer to experiments by name.
    __table_args__ = (Index("uq_experiments_name_lower", text("lower(name)"), unique=True),)

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(200))
    # The question line on the screen: what this experiment sets out to check.
    description: Mapped[str] = mapped_column(String(2000), default="")
    # Creator email. Same value as a run's `run_by`, so the Mine filter checks both.
    owner: Mapped[str] = mapped_column(String(320))
    visibility: Mapped[Visibility] = mapped_column(
        VISIBILITY_COLUMN, default=Visibility.PUBLIC, server_default=Visibility.PUBLIC.value
    )
    notify: Mapped[bool] = mapped_column(Boolean, default=True)
    slack_channel: Mapped[str | None] = mapped_column(String(80), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utcnow)


class ExperimentEditor(Base):
    """An account the owner allowed to run and configure."""

    __tablename__ = "experiment_editors"

    experiment_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("experiments.id", ondelete="CASCADE"), primary_key=True
    )
    email: Mapped[str] = mapped_column(String(320), primary_key=True)
    added_by: Mapped[str] = mapped_column(String(320))
    added_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utcnow)


class RunVariant(Base):
    """A Run on the screen: one combination (agent version x model) and its repeats within one
    batch submission.

    Each repeat is one `runs` row. A fork run follows the Run of its original run.
    """

    __tablename__ = "run_variants"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    experiment_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("experiments.id"), index=True)
    experiment: Mapped[Experiment] = relationship()
