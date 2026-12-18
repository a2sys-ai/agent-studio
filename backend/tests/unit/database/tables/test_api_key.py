import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from studio.database.base import build_session_factory
from studio.database.tables import ApiKey


def _key(**overrides) -> ApiKey:
    values = {
        "user_email": "user@example.com",
        "provider": "anthropic",
        "key_ciphertext": "gAAAAA-ciphertext",
        "key_hint": "Q4dA",
    }
    return ApiKey(**values | overrides)


async def test_one_key_per_user_and_provider(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        session.add(_key())
        session.add(_key(key_ciphertext="other", key_hint="zzzz"))

        with pytest.raises(IntegrityError):
            await session.commit()


async def test_same_provider_for_two_users_is_fine(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        session.add(_key())
        session.add(_key(user_email="other@example.com"))
        await session.commit()

        count = await session.scalar(text("select count(*) from api_keys"))

    assert count == 2


async def test_provider_is_a_free_name_not_a_fixed_list(sqlite_schema):
    """provider is a user-entered value, so it also holds names like a self-hosted proxy."""
    async with build_session_factory(sqlite_schema)() as session:
        session.add(_key(provider="example-proxy", base_url="https://llm-proxy.example.com"))
        await session.commit()
        stored = await session.scalar(text("select provider from api_keys"))

    assert stored == "example-proxy"


async def test_expected_columns_exist(sqlite_schema):
    async with sqlite_schema.connect() as conn:
        columns = await conn.run_sync(lambda c: inspect(c).get_columns("api_keys"))

    names = {c["name"] for c in columns}
    assert {
        "id",
        "user_email",
        "provider",
        "base_url",
        "key_ciphertext",
        "key_hint",
        "created_at",
        "updated_at",
    } <= names
