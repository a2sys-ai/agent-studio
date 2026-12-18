from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from studio.api.deps import CurrentUser, Session
from studio.core.config import Settings, get_settings
from studio.models.user import UserAccountName, UserRead, UserSearchResult, UserUpdate
from studio.services import users as service

router = APIRouter(prefix="/api/users", tags=["users"])


@router.get("")
async def list_users(session: Session, user: CurrentUser) -> list[UserRead]:
    return await service.list_users(session, user)


@router.get("/search")
async def search_users(
    q: Annotated[str, Query(min_length=2, max_length=320)], session: Session, _: CurrentUser
) -> UserSearchResult:
    return await service.search(session, q)


@router.get("/account-names")
async def list_account_names(session: Session, _: CurrentUser) -> list[UserAccountName]:
    return await service.account_names(session)


@router.patch("/{email}")
async def update_user(
    email: str,
    payload: UserUpdate,
    session: Session,
    user: CurrentUser,
    settings: Annotated[Settings, Depends(get_settings)],
) -> UserRead:
    return await service.update_user(session, user, email, payload, settings)


@router.delete("/{email}", status_code=204)
async def delete_user(email: str, session: Session, user: CurrentUser) -> Response:
    await service.delete_user(session, user, email)
    return Response(status_code=204)
