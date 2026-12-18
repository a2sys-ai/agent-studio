from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from studio.database.tables import Role

SignInMethod = Literal["google", "github", "password"]


class AuthMethods(BaseModel):
    """Sign-in methods the login screen offers."""

    methods: list[SignInMethod]
    # Methods that let a person create their own account from the login screen.
    signup_methods: list[SignInMethod]


class UserProfile(BaseModel):
    """The signed-in user."""

    email: str
    name: str
    picture_url: str | None
    role: Role
    # Tells the screen to show the demo banner and hide sign-out.
    demo: bool
    # Tells the screen to hide Claude Code for GitHub sign-in.
    signed_in_with: SignInMethod


class SignedInUser(BaseModel):
    """The identity stored in the cookie. It is signed, so it cannot be forged.

    It cannot be revoked instantly. `_cookie_user` in `api/deps.py` re-reads the role from the
    users row on every request.
    """

    email: str
    name: str
    picture_url: str | None = None
    role: Role
    # Tells the screen to show the demo banner. Never set for a real sign-in.
    demo: bool = False
    # The default covers cookies issued by Google sign-in before this field existed.
    signed_in_with: SignInMethod = "google"
    signed_in_at: datetime | None = None
    # Request came with an API token, not a cookie. It cannot change roles, transfer ownership or
    # create tokens.
    via_token: bool = False
