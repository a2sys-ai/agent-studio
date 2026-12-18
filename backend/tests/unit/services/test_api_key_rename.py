from studio.database.base import build_session_factory
from studio.services import api_keys

OWNER = "user@example.com"
OTHER = "other@example.com"


async def test_a_rename_alone_keeps_the_saved_date(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        row = await api_keys.upsert_api_key(
            session, OWNER, "litellm", api_key="sk-test-0001", base_url="https://gw.invalid"
        )
        saved = row.updated_at

        renamed = await api_keys.upsert_api_key(
            session,
            OWNER,
            "litellm",
            api_key=None,
            base_url="https://gw.invalid",
            rename_to="example-gw",
        )
        await session.refresh(renamed)

    assert renamed.provider == "example-gw"
    assert renamed.key_hint == "0001"
    assert renamed.updated_at == saved


async def test_a_new_key_updates_the_saved_date(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        row = await api_keys.upsert_api_key(
            session, OWNER, "litellm", api_key="sk-test-0001", base_url="https://gw.invalid"
        )
        saved = row.updated_at

        replaced = await api_keys.upsert_api_key(
            session, OWNER, "litellm", api_key="sk-test-0002", base_url="https://gw.invalid"
        )
        await session.refresh(replaced)

    assert replaced.key_hint == "0002"
    assert replaced.updated_at > saved
