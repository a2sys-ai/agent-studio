from uuid import UUID

from fastapi import APIRouter

from studio.api.deps import CurrentUser, Session
from studio.core.errors import Forbidden
from studio.models.access import ApiTokenCreate, ApiTokenCreated, ApiTokenRead
from studio.services import api_tokens as service

router = APIRouter(prefix="/api/me/api-tokens", tags=["api-tokens"])


@router.get("")
async def list_tokens(session: Session, user: CurrentUser) -> list[ApiTokenRead]:
    return await service.list_tokens(session, user.email)


@router.post("", status_code=201)
async def create_token(
    payload: ApiTokenCreate, session: Session, user: CurrentUser
) -> ApiTokenCreated:
    # A token that could mint tokens would keep access alive after the first one is deleted.
    if user.via_token:
        raise Forbidden(service.TOKEN_CANNOT_CREATE_TOKEN, code="no_token_for_token")
    return await service.create_token(session, user.email, payload)


@router.delete("/{token_id}", status_code=204)
async def revoke_token(token_id: UUID, session: Session, user: CurrentUser) -> None:
    await service.revoke_token(session, user.email, token_id)
