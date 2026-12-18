from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import JSON, Boolean, DateTime, String, Uuid, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from studio.database.base import Base, naive_utcnow


class TaskSet(Base):
    """A named set of tasks picked from one harbor dataset.

    One run covers one dataset (`_build_job_request` in services/bench.py), so a set cannot span
    datasets and is tied to one (dataset, dataset_version).
    """

    __tablename__ = "task_sets"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    # Run records refer to the set by name and it serves as a benchmark baseline, so names are
    # unique.
    name: Mapped[str] = mapped_column(String(200), unique=True)
    description: Mapped[str] = mapped_column(String(2000), default="")
    # (name, version) of the harbor registry entry. The version means nothing for the package
    # channel and may be empty (services/bench.py rejects a version on a slash name).
    dataset: Mapped[str] = mapped_column(String(200))
    dataset_version: Mapped[str | None] = mapped_column(String(200), default=None)
    # sqlite has no ARRAY, so the list is stored as JSON (docs/data-model.md).
    task_names: Mapped[list[str]] = mapped_column(
        JSONB().with_variant(JSON(), "sqlite"), default=list
    )
    # Locking freezes the content for good. If a set changed after runs referred to it, those
    # records could no longer say which tasks they ran.
    locked: Mapped[bool] = mapped_column(Boolean, default=False)
    # Hides the set from the experiment form's taskset list. It is not an access control: the
    # Datasets screen still shows it, and it can change after locking.
    archived: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # When off, the set is hidden from non-admins in lists and detail. New sets are published.
    published: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    # Display name of the session user who created it. Not an FK, for the same reason as the
    # creator in tables/agent.py.
    creator: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utcnow)

    @property
    def task_count(self) -> int:
        """The size the list shows. Responses without the name list still need it."""
        return len(self.task_names)
