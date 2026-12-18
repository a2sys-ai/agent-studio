from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from studio.database.base import Base, naive_utcnow


class CompareReport(Base):
    """A saved compare-screen setup, recalculated from the saved Runs each time it opens."""

    __tablename__ = "compare_reports"

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    # The Experiment it was saved in, kept when groups or the Baseline change, so a report whose
    # Baseline moved to another experiment's Run stays in this experiment's Saved reports.
    experiment_id: Mapped[UUID] = mapped_column(Uuid, ForeignKey("experiments.id"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    question: Mapped[str] = mapped_column(String(2000), default="")
    # PrimaryMetric in `models/compare_report.py`; the API schema validates it.
    primary_metric: Mapped[str] = mapped_column(String(32))
    # The compare request's `groups` as is ([{name, run_ids}]). No FK, so a report neither blocks
    # deleting a Run nor is deleted with it.
    groups: Mapped[list[dict[str, Any]]] = mapped_column(JSONB().with_variant(JSON(), "sqlite"))
    # null means saved without a Baseline; the screen then shows no differences or verdicts.
    base_group: Mapped[int | None] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(Text, default="")
    # By task's Task filter (TaskFilter in `models/compare_report.py`), restored on open.
    task_filter: Mapped[str] = mapped_column(String(16), default="runs", server_default="runs")
    # Display name of the creating session user; not an FK for the same reason as agents.creator.
    creator: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utcnow)
    # The list sorts by this, newest first, so edited reports come to the top.
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=naive_utcnow, index=True)
