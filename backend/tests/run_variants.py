from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from studio.core.config import DEMO_USER_EMAIL
from studio.database.tables import Experiment, ExperimentAgent, RunVariant


# Test Experiments belong to the demo user, whom the API tests act as.
async def new_variant_id(session: AsyncSession, agent_id: UUID | str | None = None) -> UUID:
    experiment_id = None
    if agent_id is not None:
        experiment_id = await session.scalar(
            select(ExperimentAgent.experiment_id)
            .where(ExperimentAgent.agent_id == UUID(str(agent_id)))
            .order_by(ExperimentAgent.added_at)
            .limit(1)
        )
    if experiment_id is None:
        experiment_id = await session.scalar(select(Experiment.id).limit(1))
    if experiment_id is None:
        experiment = Experiment(name="시험", owner=DEMO_USER_EMAIL)
        session.add(experiment)
        await session.flush()
        experiment_id = experiment.id
    variant = RunVariant(experiment_id=experiment_id)
    session.add(variant)
    await session.flush()
    return variant.id


def fresh_variant() -> RunVariant:
    return RunVariant(experiment=Experiment(name=f"시험-{uuid4().hex[:12]}", owner=DEMO_USER_EMAIL))
