"""Permissions on runs and Run groups, judged by the Experiment they belong to."""

from typing import Any
from uuid import UUID

from sqlalchemy import select, true
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.errors import Forbidden, NotFound
from studio.database.tables import Experiment, ExperimentEditor, Run, RunVariant, Visibility
from studio.models.access import Action
from studio.models.auth import SignedInUser
from studio.services import access

RUN_NOT_FOUND = "The run could not be found. It may have been deleted; open it again from the list."
VARIANT_NOT_FOUND = (
    "The run could not be found. It may have been deleted; open it again from the list."
)


def visible_experiments(viewer: SignedInUser) -> Any:
    """Condition selecting ids of Experiments visible to the user. Admins see all."""
    if access.is_admin(viewer):
        return select(Experiment.id)
    designated = select(ExperimentEditor.experiment_id).where(
        ExperimentEditor.email == viewer.email
    )
    return select(Experiment.id).where(
        (Experiment.visibility == Visibility.PUBLIC)
        | (Experiment.owner == viewer.email)
        | Experiment.id.in_(designated)
    )


def seen_by(viewer: SignedInUser | None) -> Any:
    """Condition for a `Run` query that keeps only runs of Experiments visible to the user."""
    if viewer is None:
        return true()
    shown = select(RunVariant.id).where(RunVariant.experiment_id.in_(visible_experiments(viewer)))
    return Run.variant_id.in_(shown)


async def _require(
    session: AsyncSession,
    viewer: SignedInUser,
    experiment_id: UUID | None,
    action: Action,
    missing: str,
    submitted_by: str | None = None,
    missing_code: str | None = None,
) -> None:
    experiment = None if experiment_id is None else await session.get(Experiment, experiment_id)
    if experiment is None:
        raise NotFound(missing, code=missing_code)
    subject = access.experiment(experiment)
    await access.require(
        session, viewer, subject, Action.VIEW, NotFound(missing, code=missing_code)
    )
    # Submitters can delete their own runs.
    own = action is Action.DELETE_RUN and submitted_by == viewer.email
    if own and access.can_write(viewer.role):
        return
    await access.require(session, viewer, subject, action)


async def require_experiment(
    session: AsyncSession,
    viewer: SignedInUser,
    experiment_id: UUID,
    action: Action,
    missing: str = (
        "The Experiment could not be found. It may have been deleted, or this account may not "
        "have access; open it again from the list."
    ),
    missing_code: str = "experiment_not_found",
) -> None:
    """404 when not visible, 403 when visible but not allowed."""
    await _require(session, viewer, experiment_id, action, missing, missing_code=missing_code)


async def require_run(
    session: AsyncSession, viewer: SignedInUser, run_id: UUID, action: Action
) -> None:
    row = (
        await session.execute(
            select(RunVariant.experiment_id, Run.run_by)
            .join(Run, Run.variant_id == RunVariant.id)
            .where(Run.id == run_id)
        )
    ).one_or_none()
    experiment_id, run_by = row if row is not None else (None, None)
    await _require(
        session, viewer, experiment_id, action, RUN_NOT_FOUND, run_by, missing_code="run_not_found"
    )


async def require_variant(
    session: AsyncSession, viewer: SignedInUser, variant_id: UUID, action: Action
) -> None:
    variant = await session.get(RunVariant, variant_id)
    experiment_id = None if variant is None else variant.experiment_id
    submitted_by = None
    if variant is not None and action is Action.DELETE_RUN:
        # A group belongs to one person only if that person submitted every repeat in it.
        people = set(await session.scalars(select(Run.run_by).where(Run.variant_id == variant_id)))
        submitted_by = next(iter(people)) if len(people) == 1 else None
    await _require(
        session,
        viewer,
        experiment_id,
        action,
        VARIANT_NOT_FOUND,
        submitted_by,
        missing_code="variant_not_found",
    )


def member_only(viewer: SignedInUser) -> None:
    """Writes allowed to any member who can view (leaving an analysis rating)."""
    if not access.can_write(viewer.role):
        raise Forbidden(
            "A Viewer cannot leave a rating. Ask an Admin to change the role.",
            code="viewer_cannot_rate",
        )
