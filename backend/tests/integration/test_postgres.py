"""Checks that only hold on Postgres; sqlite's dialect differs too much to stand in."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import text

from alembic_commands import alembic
from run_variants import fresh_variant
from studio.core.errors import ValidationFailed
from studio.database.base import Base, build_session_factory
from studio.database.tables import (
    CompareReport,
    Role,
    Rollout,
    RolloutStatus,
    Run,
    RunKind,
    RunStatus,
)
from studio.models.auth import SignedInUser
from studio.models.compare import CompareGroupInput
from studio.models.compare_report import CompareReportCreate, CompareReportUpdate
from studio.providers.gcp.gcs import GCSNotFound
from studio.services import compare_reports, rollout_records, rollouts

pytestmark = pytest.mark.integration


async def test_session_round_trips_against_postgres(postgres_engine):
    session_factory = build_session_factory(postgres_engine)

    async with session_factory() as session:
        assert await session.scalar(text("select 1")) == 1


async def test_jsonb_is_a_real_jsonb_column(postgres_engine):
    """Once models use JSONB, both the sqlite variant and this test must pass."""
    async with postgres_engine.begin() as conn:
        await conn.execute(text("create temporary table probe (payload jsonb)"))
        await conn.execute(text("""insert into probe values ('{"a": 1}'::jsonb)"""))
        value = await conn.scalar(text("select payload->>'a' from probe"))

    assert value == "1"


async def test_migrations_go_up_and_back_down(postgres_engine, postgres_url):
    """Check alembic really round-trips on Postgres; the sqlite round trip does not prove it.

    It takes postgres_engine so it is skipped together when there is no DB.
    """

    await alembic(postgres_url, "upgrade", "head")
    assert "(head)" in await alembic(postgres_url, "current")
    await alembic(postgres_url, "downgrade", "base")
    assert "(head)" not in await alembic(postgres_url, "current")


async def test_migrations_build_the_schema_the_models_declare(postgres_engine, postgres_url):
    """Unit tests use sqlite built by create_all from the models while deploys use migrations, so a
    mismatch would pass unit tests yet differ in deployed DBs. Ends at base to keep the empty-DB
    assumption of other tests.
    """
    await alembic(postgres_url, "upgrade", "head")
    try:
        # On any difference `alembic check` raises an exception listing it.
        await alembic(postgres_url, "check")
    finally:
        await alembic(postgres_url, "downgrade", "base")


async def test_only_an_existing_installation_gets_the_default_publications_mark(
    postgres_engine, postgres_url
):
    """A new database must stay unmarked so its first list publishes the runnable versions.
    Ends at base to keep the empty-DB assumption of other tests."""
    mark = text("select count(*) from install_marks where name = 'default_dataset_publications'")
    try:
        await alembic(postgres_url, "upgrade", "head")
        async with postgres_engine.connect() as conn:
            new_installation = await conn.scalar(mark)
        await alembic(postgres_url, "downgrade", "base")

        await alembic(postgres_url, "upgrade", "0005")
        async with postgres_engine.begin() as conn:
            await conn.execute(
                text(
                    "insert into users (email, name, role, created_at)"
                    " values ('user@example.com', 'User', 'member', now())"
                )
            )
        await alembic(postgres_url, "upgrade", "head")
        async with postgres_engine.connect() as conn:
            existing_installation = await conn.scalar(mark)
        await alembic(postgres_url, "downgrade", "base")

        # Every account deleted, but the installation once created its sample.
        await alembic(postgres_url, "upgrade", "0005")
        async with postgres_engine.begin() as conn:
            await conn.execute(text("insert into install_marks values ('sample', now())"))
        await alembic(postgres_url, "upgrade", "head")
        async with postgres_engine.connect() as conn:
            without_users = await conn.scalar(mark)
    finally:
        await alembic(postgres_url, "downgrade", "base")

    assert (new_installation, existing_installation, without_users) == (0, 1, 1)


async def test_a_database_at_0001_drops_its_global_keys_on_upgrade(postgres_engine, postgres_url):
    """Databases created before global keys left the release (0001 to 0006) hold the table, maybe
    with rows. The upgrade drops it with its rows; a downgrade brings back an empty table. Ends at
    base to keep the empty-DB assumption of other tests."""
    exists = text("select to_regclass('public.global_api_keys') is not null")
    try:
        await alembic(postgres_url, "upgrade", "0001")
        async with postgres_engine.begin() as conn:
            await conn.execute(
                text(
                    "insert into global_api_keys"
                    " (provider, key_ciphertext, key_hint, updated_by, updated_at)"
                    " values ('openai', 'cipher', 'Zz12', 'admin@example.com', now())"
                )
            )
        await alembic(postgres_url, "upgrade", "head")
        async with postgres_engine.connect() as conn:
            after_upgrade = await conn.scalar(exists)
        await alembic(postgres_url, "downgrade", "0006")
        async with postgres_engine.connect() as conn:
            after_downgrade = await conn.scalar(exists)
            rows = await conn.scalar(text("select count(*) from global_api_keys"))
    finally:
        await alembic(postgres_url, "downgrade", "base")

    assert (after_upgrade, after_downgrade, rows) == (False, True, 0)


async def test_the_fork_sync_skips_a_run_another_replica_holds(postgres_engine):
    """Every replica runs the fork cycle. A fork run held by another pod is skipped without reading
    GCS and moved on the next cycle after the lock is released. sqlite ignores FOR UPDATE, so unit
    tests cannot cover this.

    Builds the schema like the test above and drops it at the end.
    """
    reads: list[str] = []

    class Gcs:
        async def read_text(self, source_uri: str, name: str) -> str:
            reads.append(name)
            raise GCSNotFound(name)

    try:
        async with postgres_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        session_factory = build_session_factory(postgres_engine)
        name = f"fork-lock-probe-{uuid4().hex[:8]}"
        async with session_factory() as session:
            rollout = Rollout(
                harness="mini-swe-agent",
                model="m",
                status=RolloutStatus.QUEUED,
                labels={},
                created_by="probe@example.com",
            )
            session.add(rollout)
            await session.flush()
            run = Run(
                run_id=name,
                variant=fresh_variant(),
                agent="probe",
                agent_ref="main",
                model="m",
                benchmark="b",
                subset="s",
                status=RunStatus.COMPLETED,
                resolved=0,
                done=0,
                cost_usd=0,
                kind=RunKind.FORK,
                rollout_id=rollout.id,
                source_uri="gs://probe/runs/x/",
            )
            session.add(run)
            await session.commit()
            run_id, rollout_id = run.id, rollout.id

        async with session_factory() as holder:
            await holder.get(Run, run_id, with_for_update={"of": Run})
            # Without skipping, rewriting the locked row would wait on the holder; surface the
            # hang as a failure.
            await asyncio.wait_for(rollouts.sync_forks_once(session_factory, gcs=Gcs()), 10)

            assert reads == []

        await rollouts.sync_forks_once(session_factory, gcs=Gcs())

        assert reads != []
        async with session_factory() as session:
            settled = await session.get(Rollout, rollout_id)
            assert settled is not None
            assert settled.status is RolloutStatus.FAILED

    finally:
        async with postgres_engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)


async def test_a_started_mark_does_not_overwrite_a_finished_fork(postgres_engine):
    """If another session commits a finished result after the fork cycle read the rollout as
    queued, the late running mark must not overwrite it, or the run is never picked again and the
    rollout stays running. The overlap of two sessions is checked on Postgres, the deployed DB.

    Builds the schema like the test above and drops it at the end.
    """
    try:
        async with postgres_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        session_factory = build_session_factory(postgres_engine)
        async with session_factory() as session:
            rollout = Rollout(
                harness="mini-swe-agent",
                model="m",
                status=RolloutStatus.QUEUED,
                labels={},
                created_by="probe@example.com",
            )
            session.add(rollout)
            await session.commit()
            rollout_id = rollout.id

        async with session_factory() as marking:
            # The session marking running reads queued.
            read = await marking.get(Rollout, rollout_id)
            assert read is not None
            assert read.status is RolloutStatus.QUEUED
            # Meanwhile another session commits the finished result first.
            async with session_factory() as finishing:
                await rollout_records.finished(
                    finishing,
                    rollout_id,
                    record_uri="gs://probe/trial/",
                    record={"replay": {"status": "unchecked"}},
                    reward=1.0,
                    labels={},
                )
                await finishing.commit()
            await rollout_records.started(marking, rollout_id)
            await marking.commit()

        async with session_factory() as session:
            settled = await session.get(Rollout, rollout_id)
            assert settled is not None
            assert settled.status is RolloutStatus.COMPLETED

    finally:
        async with postgres_engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)


ADMIN = SignedInUser(email="user@example.com", name="User", role=Role.ADMIN)


async def test_overlapping_report_edits_cannot_leave_a_missing_baseline(postgres_engine):
    """Overlapping edits that shrink the groups and change the base group never leave the base
    group pointing outside the groups.

    Without locking, the later request passes the check against the group count before the earlier
    commit, and unchanged columns are left out of the UPDATE, so the two requests' values mix.
    sqlite ignores FOR UPDATE, so unit tests cannot cover this.

    Builds the schema like the test above and drops it at the end.
    """
    try:
        async with postgres_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        session_factory = build_session_factory(postgres_engine)
        async with session_factory() as session:
            runs = [
                Run(
                    run_id=f"report-lock-probe-{uuid4().hex[:8]}",
                    variant=fresh_variant(),
                    agent="probe",
                    agent_ref="main",
                    model="m",
                    benchmark="b",
                    subset="s",
                    status=RunStatus.COMPLETED,
                    resolved=0,
                    done=0,
                    cost_usd=0,
                )
                for _ in range(3)
            ]
            session.add_all(runs)
            await session.flush()
            groups = [
                CompareGroupInput(name=f"g{i}", run_ids=[run.id]) for i, run in enumerate(runs)
            ]
            report = await compare_reports.create(
                session,
                ADMIN,
                CompareReportCreate(
                    experiment_id=runs[0].variant.experiment_id,
                    title="t",
                    primary_metric="success_rate",
                    groups=groups,
                    base_group=0,
                ),
            )
            await session.commit()
            report_id = report.id

        async with session_factory() as first:
            await compare_reports.update(
                first, ADMIN, report_id, CompareReportUpdate(groups=groups[:2])
            )

            async def move_baseline() -> None:
                async with session_factory() as second:
                    await compare_reports.update(
                        second, ADMIN, report_id, CompareReportUpdate(base_group=2)
                    )
                    await second.commit()

            moving = asyncio.create_task(move_baseline())
            await asyncio.sleep(0.5)
            await first.commit()

        with pytest.raises(ValidationFailed):
            await moving

        async with session_factory() as session:
            saved = await session.get(CompareReport, report_id)
            assert saved is not None
            assert len(saved.groups) == 2
            assert saved.base_group == 0

    finally:
        async with postgres_engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
