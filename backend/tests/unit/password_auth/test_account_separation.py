import pytest

from studio.core.errors import Unauthorized
from studio.database.base import Base, build_session_factory
from studio.database.tables import User
from studio.providers.google import GoogleProfile
from studio.services.auth import sign_in, sign_in_method

PROFILE = GoogleProfile(
    email="admin@example.com",
    subject="108",
    email_verified=True,
    name="Someone",
    picture_url=None,
    hosted_domain="example.com",
)


async def test_a_google_sign_in_with_a_password_accounts_email_is_refused(sqlite_engine):
    async with sqlite_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with build_session_factory(sqlite_engine)() as session:
        session.add(
            User(email="admin@example.com", name="A", sign_in_method="password", account_id="7")
        )
        await session.commit()

        with pytest.raises(Unauthorized):
            await sign_in(session, PROFILE, allowed_domain="example.com")


@pytest.mark.parametrize("method", ["google", "github", "password"])
def test_a_token_call_reports_the_stored_sign_in_method(method):
    assert sign_in_method(User(email="who@example.com", sign_in_method=method)) == method
