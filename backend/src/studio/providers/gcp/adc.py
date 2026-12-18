"""ADC token retrieval shared by the GCP clients. Callers choose the scope and failure exception."""

import asyncio


async def bearer_token(
    credentials: object | None, scope: str, fail: type[Exception]
) -> tuple[object, str]:
    """A valid token and the credentials holding it. Credentials load on the first call.

    Loading them at construction would stop the app from starting locally without ADC.
    """
    if credentials is None:
        credentials = await asyncio.to_thread(_load, scope, fail)
    if not credentials.valid:  # type: ignore[attr-defined]
        # refresh is blocking HTTP, so it runs off the event loop.
        try:
            await asyncio.to_thread(_refresh, credentials)
        except Exception as exc:
            raise fail(f"credential refresh failed: {exc}") from exc
    return credentials, credentials.token  # type: ignore[attr-defined]


def _load(scope: str, fail: type[Exception]) -> object:
    import google.auth
    from google.auth.exceptions import GoogleAuthError

    try:
        credentials, _project = google.auth.default(scopes=[scope])
    except GoogleAuthError as exc:
        raise fail(f"no application default credentials: {exc}") from exc
    return credentials


def _refresh(credentials: object) -> None:
    from google.auth.transport.requests import Request

    credentials.refresh(Request())  # type: ignore[attr-defined]
