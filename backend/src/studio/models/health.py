from pydantic import BaseModel

from studio.core.config import Env


class Health(BaseModel):
    """The running build: the package version and the commit it was built from."""

    status: str
    version: str
    env: Env
    commit: str | None = None
    # The address Report an issue in the user menu opens. Empty tells the screen to hide it.
    issue_report_url: str
