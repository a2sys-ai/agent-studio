import asyncio

import pytest
from sqlalchemy import text

LOCK_WAIT_SECONDS = 10


async def waits_for_lock(engine, task: asyncio.Task) -> None:
    """Confirm on Postgres that a task is waiting on another transaction's row lock."""
    async with engine.connect() as conn:
        for _ in range(LOCK_WAIT_SECONDS * 20):
            if task.done():
                pytest.fail(f"did not wait for the row lock: {task.exception() or task.result()}")
            waiting = await conn.scalar(
                text(
                    "select count(*) from pg_stat_activity "
                    "where wait_event_type = 'Lock' and datname = current_database()"
                )
            )
            if waiting:
                return
            # pg_stat_activity keeps returning the transaction's first snapshot until it ends,
            # so without ending it a wait that starts after the first query is never seen.
            await conn.rollback()
            await asyncio.sleep(0.05)
    pytest.fail("never waited for the row lock")
