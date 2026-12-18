from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import JSON, DateTime, ForeignKey, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from studio.database.base import Base, naive_utcnow


class Agent(Base):
    """Settings for one agent to run. It joins Experiments through `ExperimentAgent`, and several
    Experiments can share one agent. A commit is a version, not the identity."""

    __tablename__ = "agents"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    # Globally unique slug, shaped by `AGENT_NAME_PATTERN` in `models/agent.py`. It is also what
    # tells apart two agents with the same settings.
    name: Mapped[str] = mapped_column(String(50), unique=True)
    # What this Agent runs with; `RUNTIMES` in `services/runs.py` lists the values. Not an Enum
    # column, so a new runtime needs no CHECK migration; registration validates it.
    runtime: Mapped[str] = mapped_column(String(50))
    # "owner/name". Checked to exist on GitHub at registration. Empty for Agents whose runtime needs
    # no repo.
    repo: Mapped[str] = mapped_column(String(200), default="")
    branch: Mapped[str] = mapped_column(String(200), default="")
    # Where the agent package sits in the repo. Empty means the repo root is the package. Monorepos
    # need it because the root is not installable (e.g. a Cargo workspace).
    package_dir: Mapped[str] = mapped_column(String(200), default="", server_default="")
    # Entry file to run, relative to `package_dir`. Empty means the adapter default, `main.py`.
    # Repos declaring `[project.scripts]` run that script regardless.
    entry_file: Mapped[str] = mapped_column(String(200), default="", server_default="")
    description: Mapped[str] = mapped_column(String(2000), default="")
    # Free-form labels from the registrant. sqlite has no ARRAY, so they are stored as JSON
    # (docs/data-model.md). Filtering on them would need a proper column.
    labels: Mapped[list[str]] = mapped_column(JSONB().with_variant(JSON(), "sqlite"), default=list)
    # Display name of the session user who registered it. The cookie identity does not require a
    # users row (deps.SignedInUser), so this is a name rather than an FK. The list filter uses it.
    creator: Mapped[str] = mapped_column(String(200))
    # Display names can collide, so the registrant is identified by email.
    # Null for agents created before this column, whose registrant is unknown.
    creator_email: Mapped[str | None] = mapped_column(String(320), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utcnow)


class ExperimentAgent(Base):
    """Link saying one Experiment uses one agent. Archiving is recorded on this row too.

    Run submission and unlinking lock this row so the link cannot disappear between the check and
    saving the Run (`_lock_link` in `services/runs.py`, `remove_agent` in `services/agents.py`).
    """

    __tablename__ = "experiment_agents"

    experiment_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("experiments.id"), primary_key=True
    )
    agent_id: Mapped[UUID] = mapped_column(
        Uuid, ForeignKey("agents.id"), primary_key=True, index=True
    )
    # Email of whoever linked it. Null for links made before this table recorded it.
    added_by: Mapped[str | None] = mapped_column(String(320), default=None)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utcnow)
    # Set when the link is retired from this Experiment's list and Run submission. The Experiment's
    # run history remains, so the row is kept. Links in other Experiments are unaffected.
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
