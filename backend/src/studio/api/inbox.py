from fastapi import APIRouter

from studio.api.deps import CurrentUser, Session
from studio.models.inbox import InboxRead
from studio.services import inbox as service

# The /me path fixes the owner, so no route reaches another user's inbox.
router = APIRouter(prefix="/api/me/inbox", tags=["inbox"])


@router.get("")
async def show_inbox(session: Session, user: CurrentUser) -> InboxRead:
    return await service.read_inbox(session, user.email)


@router.post("/seen", status_code=204)
async def mark_inbox_seen(session: Session, user: CurrentUser) -> None:
    await service.mark_seen(session, user.email)
