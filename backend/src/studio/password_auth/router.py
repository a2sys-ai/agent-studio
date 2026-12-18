from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from studio.api.deps import SESSION_USER, CurrentUser, get_session
from studio.core.config import Settings, get_settings
from studio.core.errors import Forbidden, NotFound
from studio.database.tables import Role, User
from studio.models.auth import SignedInUser, UserProfile
from studio.models.user import UserRead
from studio.password_auth import service
from studio.password_auth.hashing import MAX_PASSWORD_LENGTH
from studio.services import access

router = APIRouter(prefix="/api/auth/password", tags=["auth"])


class PasswordLogin(BaseModel):
    email: str = Field(max_length=320)
    password: str = Field(max_length=MAX_PASSWORD_LENGTH)


@router.post("/login")
async def login(
    body: PasswordLogin, request: Request, session: Annotated[AsyncSession, Depends(get_session)]
) -> UserProfile:
    user = await service.sign_in(session, body.email, body.password)
    return _start_session(request, user)


def _start_session(request: Request, user: User) -> UserProfile:
    request.session.clear()
    signed_in = SignedInUser(
        email=user.email,
        name=user.name,
        picture_url=user.picture_url,
        role=user.role,
        signed_in_with="password",
        signed_in_at=user.last_login_at,
    )
    request.session[SESSION_USER] = signed_in.model_dump(mode="json")
    return UserProfile(
        email=user.email,
        name=user.name,
        picture_url=user.picture_url,
        role=user.role,
        demo=False,
        signed_in_with="password",
    )


PASSWORD_ACCOUNT_ONLY = (
    "Only accounts that sign in with a password can change their password. Manage sign-in "
    "with the Google or GitHub account used to sign in."
)
NO_TOKEN = "Passwords cannot be managed with an API token. Sign in to the app and try again."
ADMIN_ONLY = "Only an Admin can perform this action. Ask an Admin."

Session = Annotated[AsyncSession, Depends(get_session)]


def _password_user(user: CurrentUser) -> SignedInUser:
    if user.demo or user.signed_in_with != "password":
        raise Forbidden(PASSWORD_ACCOUNT_ONLY, code="password_account_only")
    return user


def _password_cookie_user(user: Annotated[SignedInUser, Depends(_password_user)]) -> SignedInUser:
    if user.via_token:
        raise Forbidden(NO_TOKEN, code="no_token_for_password")
    return user


def _admin_cookie_user(user: CurrentUser) -> SignedInUser:
    if user.via_token:
        raise Forbidden(NO_TOKEN, code="no_token_for_password")
    if not access.is_admin(user):
        raise Forbidden(ADMIN_ONLY, code="admin_only")
    return user


PasswordUser = Annotated[SignedInUser, Depends(_password_user)]
PasswordCookieUser = Annotated[SignedInUser, Depends(_password_cookie_user)]
AdminCookieUser = Annotated[SignedInUser, Depends(_admin_cookie_user)]


class PasswordState(BaseModel):
    changed_at: datetime


class PasswordChange(BaseModel):
    current_password: str = Field(max_length=MAX_PASSWORD_LENGTH)
    new_password: str = Field(max_length=MAX_PASSWORD_LENGTH + 1)


class PasswordReset(BaseModel):
    password: str = Field(max_length=MAX_PASSWORD_LENGTH + 1)


class UserCreate(BaseModel):
    email: str = Field(max_length=320)
    name: str = Field(max_length=1000)
    role: Literal["admin", "member", "viewer"] = "member"
    password: str = Field(max_length=MAX_PASSWORD_LENGTH + 1)


@router.get("")
async def show(user: PasswordUser, session: Session) -> PasswordState:
    return PasswordState(changed_at=await service.password_changed_at(session, user.email))


@router.post("", status_code=204)
async def change(
    body: PasswordChange, request: Request, user: PasswordCookieUser, session: Session
) -> Response:
    now = await service.change_password(
        session, user.email, body.current_password, body.new_password
    )
    # Every other cookie of this user is now older than `sessions_valid_after`. This one is
    # written again with the new time so this browser stays signed in.
    request.session[SESSION_USER] = user.model_copy(update={"signed_in_at": now}).model_dump(
        mode="json"
    )
    return Response(status_code=204)


class SignUp(BaseModel):
    email: str = Field(max_length=320)
    name: str = Field(max_length=1000)
    password: str = Field(max_length=MAX_PASSWORD_LENGTH + 1)


SIGN_UP_OFF = "Sign-ups are not available here. Ask an Admin to add the account."


def _signup_open(request: Request) -> None:
    if "password" not in request.app.state.signup_methods:
        raise NotFound(SIGN_UP_OFF, code="sign_up_off")


# Registered even when sign-up is off: without it the SPA fallback would answer 405, not 404.
@router.post("/signup", status_code=201, dependencies=[Depends(_signup_open)])
async def sign_up(
    body: SignUp,
    request: Request,
    session: Session,
    settings: Annotated[Settings, Depends(get_settings)],
) -> UserProfile:
    user = await service.sign_up(
        session,
        body.email,
        body.name,
        body.password,
        allowed_domain=settings.allowed_email_domain,
    )
    return _start_session(request, user)


users_router = APIRouter(prefix="/api/users", tags=["users"])


@users_router.post("", status_code=201)
async def create_user(body: UserCreate, _: AdminCookieUser, session: Session) -> UserRead:
    return await service.create_user(session, body.email, body.name, Role(body.role), body.password)


@users_router.post("/{email}/password", status_code=204)
async def reset_password(
    email: str, body: PasswordReset, admin: AdminCookieUser, session: Session
) -> Response:
    await service.reset_password(session, admin.email, email, body.password)
    return Response(status_code=204)
