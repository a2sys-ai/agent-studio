from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from studio.models.credential import AccountEmail

# Only the scheme is enforced. A plausible but wrong address is caught by the check call before
# saving.
BASE_URL_PATTERN = r"^https?://"

# Lowercase slug. It is a path segment and feeds the run runtime's environment variable names.
PROVIDER_PATTERN = r"^[a-z0-9][a-z0-9._-]*$"


class ApiKeyUpsert(BaseModel):
    """What the settings screen's key form sends to register or replace a key."""

    # SecretStr keeps the plaintext out of logs and repr. Left empty on replace, the current key
    # stays.
    api_key: SecretStr | None = Field(default=None, min_length=1, max_length=500)
    base_url: str | None = Field(default=None, pattern=BASE_URL_PATTERN, max_length=500)
    # New provider name when renaming on replace. Empty keeps the name in the path.
    rename_to: str | None = Field(default=None, pattern=PROVIDER_PATTERN, max_length=50)
    # Claude account that issued the key, sent with Claude Code telemetry for anthropic keys going
    # to the official address. Required with a key for provider `anthropic`; leaving it out
    # without a key keeps the stored value.
    account_email: AccountEmail = None


class ApiKeyCheck(BaseModel):
    """The runtime a workflow step calls this provider with. Each runtime needs its own route."""

    runtime: Literal["claude", "codex"]


class ApiKeyCheckRead(BaseModel):
    """Whether the provider address accepts that runtime's route. `missing` means the route does not
    exist, `unknown` that it could not be checked."""

    status: Literal["ok", "missing", "unknown"]


class ApiKeyRead(BaseModel):
    """One key row on the settings screen. The plaintext is nowhere; the hint is all there is."""

    model_config = ConfigDict(from_attributes=True)

    provider: str
    base_url: str | None
    key_hint: str
    account_email: str | None = None
    updated_at: datetime
    # Names of my workflows whose latest version has a step or reviewer calling this provider.
    in_use: list[str] = Field(default_factory=list)
