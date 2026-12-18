from datetime import datetime

import pytest
from sqlalchemy.exc import IntegrityError

from studio.database.base import build_session_factory
from studio.database.tables import ApiToken


def _token(**overrides) -> ApiToken:
    values = {
        "user_email": "user@example.com",
        "name": "ci",
        "token_hash": "a" * 64,
        "hint": "Q4dA",
        "expires_at": datetime(2027, 1, 1),
    }
    return ApiToken(**values | overrides)


async def test_one_name_per_user(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        session.add(_token())
        session.add(_token(token_hash="b" * 64))

        with pytest.raises(IntegrityError):
            await session.commit()


async def test_a_hash_belongs_to_one_token(sqlite_schema):
    async with build_session_factory(sqlite_schema)() as session:
        session.add(_token())
        session.add(_token(user_email="other@example.com"))

        with pytest.raises(IntegrityError):
            await session.commit()
