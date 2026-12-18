from typing import Annotated, Literal

from pydantic import BeforeValidator

from studio.models.credential import orm_value

VisibilityName = Literal["private", "public"]
StoredVisibility = Annotated[VisibilityName, BeforeValidator(orm_value)]
