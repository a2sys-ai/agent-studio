import enum
from typing import Annotated, Any

from pydantic import Field


def orm_value(value: Any) -> Any:
    # The ORM column holds the Enum member; the API contract is the string value.
    return value.value if isinstance(value, enum.Enum) else value


# Claude account email. The runner appends it to `OTEL_RESOURCE_ATTRIBUTES` as `enduser.id=<value>`,
# so the separators (`,` `=`) and whitespace are rejected. The api_key model uses the same rule.
ACCOUNT_EMAIL_PATTERN = r"^[^@\s,=]+@[^@\s,=]+$"
AccountEmail = Annotated[str | None, Field(pattern=ACCOUNT_EMAIL_PATTERN, max_length=320)]
