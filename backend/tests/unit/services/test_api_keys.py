from sqlalchemy import text

from studio.database.base import build_session_factory
from studio.services.api_keys import decrypt_api_key, list_api_keys, upsert_api_key


async def test_each_user_sees_only_their_own_keys(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        await upsert_api_key(
            session, "user@example.com", "anthropic", api_key="sk-a", base_url=None
        )
        await upsert_api_key(session, "other@example.com", "openai", api_key="sk-b", base_url=None)

        mine = await list_api_keys(session, "user@example.com")

    assert [key.provider for key in mine] == ["anthropic"]


async def test_the_database_holds_ciphertext_not_the_key(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        await upsert_api_key(
            session, "user@example.com", "anthropic", api_key="sk-plain", base_url=None
        )
        stored = await session.scalar(text("select key_ciphertext from api_keys"))

    assert "sk-plain" not in stored
    assert decrypt_api_key(stored) == "sk-plain"
