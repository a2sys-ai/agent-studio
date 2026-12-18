from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

InboxStatus = Literal["completed", "succeeded", "failed", "stopped", "stuck", "waiting"]


class InboxItemRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    status: InboxStatus
    title: str
    body: str
    link: str
    created_at: datetime


class InboxRead(BaseModel):
    items: list[InboxItemRead]
    unread: int
