import asyncio
import ipaddress
import socket
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Path, Request

from studio.api.deps import CurrentUser, Session
from studio.core.config import get_settings
from studio.core.errors import BadGateway, Conflict, NotFound, ValidationFailed
from studio.database.tables import ApiKey
from studio.models.api_key import (
    PROVIDER_PATTERN,
    ApiKeyCheck,
    ApiKeyCheckRead,
    ApiKeyRead,
    ApiKeyUpsert,
)
from studio.providers.llm.openai_compatible import (
    LlmClient,
    LlmEndpointUnknown,
    LlmKeyRejected,
    LlmProviderError,
    endpoint_of,
)
from studio.services import api_keys as service

# The /me path fixes the owner, so no route reaches another user's keys.
router = APIRouter(prefix="/api/me/api-keys", tags=["api-keys"])

KEY_REJECTED = "The provider rejected this API key. Check the key and enter it again."
PROVIDER_UNAVAILABLE = (
    "The key was not saved because the provider could not be reached. Try again in a moment."
)
BASE_URL_REQUIRED = "A custom provider needs a Base URL. Enter the Base URL."
API_KEY_NOT_FOUND = "No API key is registered for this provider. Register a key first."
API_KEY_REQUIRED = "A new provider needs an API key. Enter the key."
PROVIDER_TAKEN = "An API key is already registered under this provider name. Use a different name."
ACCOUNT_EMAIL_REQUIRED = (
    "An Anthropic API key requires the email of the account that issued the key. Enter the email."
)
INVALID_BASE_URL = "This Base URL is not a valid address. Check the address and try again."
PRIVATE_BASE_URL = (
    "This Base URL points to a private network address. Use a public address, or ask an "
    "Admin to allow this host."
)
# Provider whose keys need the issuing account email, whatever the Base URL.
ACCOUNT_PROVIDER = "anthropic"
# Route the runtime SDK calls under the provider address: Anthropic Messages for Claude Code,
# Responses for Codex.
RUNTIME_ROUTES = {"claude": "/v1/messages", "codex": "/v1/responses"}


def get_llm_client(request: Request) -> LlmClient:
    """Every request shares the one client created at lifespan."""
    return request.app.state.llm


Llm = Annotated[LlmClient, Depends(get_llm_client)]
# A user-entered name, so not an enum. Only the format is checked, narrowly.
Provider = Annotated[str, Path(pattern=PROVIDER_PATTERN, max_length=50)]


async def refuse_private_base_url(base_url: str | None) -> None:
    """Refuse with 422 a requested Base URL that goes to an address that is not public. The
    official address used when the request gives none (`DEFAULT_BASE_URLS`) is not the user's
    choice, so it is not checked.

    The registration check (`validate_key`) sends a request from the server to that address.
    Unchecked, a signed-in user could make the server call its own network (cloud metadata,
    services on the same network).

    A name the operator lists in `allowed_private_llm_hosts` passes as is, and a listed IP or CIDR
    passes the resolved addresses inside it. A name is refused if any address it resolves to is
    neither public nor inside a listed IP or CIDR.
    """
    if base_url is None:
        return
    try:
        # Parse with httpx, which sends the check request, to get the name it actually calls
        # (IDNA-encoded ASCII). Another parser could judge a different name than the request uses.
        host = httpx.URL(base_url).raw_host.decode("ascii")
    except httpx.InvalidURL as exc:
        # An address whose destination is unknown cannot be judged public, so it is refused.
        raise ValidationFailed(INVALID_BASE_URL, code="invalid_base_url") from exc
    if not host:
        raise ValidationFailed(INVALID_BASE_URL, code="invalid_base_url")
    entries = [e.strip() for e in get_settings().allowed_private_llm_hosts.split(",") if e.strip()]
    # Names are compared and resolved exactly as written, trailing dot included: a name with and
    # without the trailing dot can resolve differently (`openai_compatible.host_ends_with_a_dot`).
    if host in {entry.lower() for entry in entries}:
        return
    networks = []
    for entry in entries:
        try:
            networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            continue
    for address in await _addresses(host):
        if not _is_public(address) and not any(address in network for network in networks):
            raise ValidationFailed(PRIVATE_BASE_URL, code="private_base_url")


def _is_public(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Whether the address is public. Python 3.12's `is_global` is true for IPv6 site-local
    (`fec0::/10`, a deprecated private range) and multicast addresses."""
    return (
        address.is_global
        and not address.is_multicast
        and not getattr(address, "is_site_local", False)
    )


async def _addresses(host: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Addresses the host points to, resolved with the same resolver (`getaddrinfo`) as the
    check request."""
    try:
        return [ipaddress.ip_address(host)]
    except ValueError:
        pass
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        # A name that does not resolve fails the check request too, with 502.
        return []
    except UnicodeError as exc:
        # An empty label (`a..com`) or one over 63 characters passes httpx but is no host name.
        raise ValidationFailed(INVALID_BASE_URL, code="invalid_base_url") from exc
    return [ipaddress.ip_address(info[4][0]) for info in found]


def _to_read(row: ApiKey, used: dict[str, list[str]]) -> ApiKeyRead:
    return ApiKeyRead.model_validate(row).model_copy(update={"in_use": used.get(row.provider, [])})


@router.get("")
async def list_api_keys(session: Session, user: CurrentUser) -> list[ApiKeyRead]:
    return [_to_read(row, {}) for row in await service.list_api_keys(session, user.email)]


@router.put("/{provider}")
async def upsert_api_key(
    provider: Provider,
    payload: ApiKeyUpsert,
    session: Session,
    user: CurrentUser,
    llm: Llm,
) -> ApiKeyRead:
    """When the key or address changes, save only if the check passes; a dead key would otherwise
    fail later at experiment submission. Renaming with `rename_to` also updates my workflows and
    agents that use the name."""
    stored = await service.find_api_key(session, user.email, provider)
    api_key = payload.api_key.get_secret_value() if payload.api_key else None
    if stored is None and api_key is None:
        raise ValidationFailed(API_KEY_REQUIRED, code="api_key_required")
    name = payload.rename_to or provider
    if name != provider:
        if stored is None:
            raise NotFound(API_KEY_NOT_FOUND, code="api_key_not_found")
        if await service.find_api_key(session, user.email, name) is not None:
            raise Conflict(PROVIDER_TAKEN, code="provider_taken")
    # Setting a key under anthropic requires the email, so key costs are billed to the right
    # account. null would clear the stored email, so it is refused.
    sent_email = "account_email" in payload.model_fields_set
    becomes_account = api_key is not None or provider != ACCOUNT_PROVIDER
    if name == ACCOUNT_PROVIDER and (
        (sent_email and payload.account_email is None) or (becomes_account and not sent_email)
    ):
        raise ValidationFailed(ACCOUNT_EMAIL_REQUIRED, code="account_email_required")

    # Save the address the check called, not the request value. Providers with a known endpoint
    # register without one (`DEFAULT_BASE_URLS`), and the Job pod could not rebuild it otherwise.
    base_url = endpoint_of(name, payload.base_url)
    if stored is None or api_key is not None or base_url != stored.base_url:
        key = api_key if api_key is not None else service.decrypt_api_key(stored.key_ciphertext)
        await refuse_private_base_url(payload.base_url)
        try:
            await llm.validate_key(name, key, base_url=base_url)
        except LlmEndpointUnknown as exc:
            raise ValidationFailed(BASE_URL_REQUIRED, code="base_url_required") from exc
        except LlmKeyRejected as exc:
            # The request is well-formed but the value is wrong: 422, like a repo typo in agents.
            raise ValidationFailed(KEY_REJECTED, code="api_key_rejected") from exc
        except LlmProviderError as exc:
            raise BadGateway(PROVIDER_UNAVAILABLE, code="provider_unavailable") from exc

    row = await service.upsert_api_key(
        session,
        user.email,
        provider,
        api_key=api_key,
        base_url=base_url,
        rename_to=name if name != provider else None,
        # A request without the field keeps the stored value, so renaming does not clear the email.
        account_email=(
            payload.account_email if sent_email else stored.account_email if stored else None
        ),
    )
    return _to_read(row, {})


@router.post("/{provider}/check")
async def check_api_key(
    provider: Provider,
    payload: ApiKeyCheck,
    request: Request,
    user: CurrentUser,
    llm: Llm,
) -> ApiKeyCheckRead:
    """Whether this provider address accepts the format the runtime calls. Asked by the workflow
    step panel when picking a provider. Sends an empty body to check the route exists, without
    calling a model."""
    # Read the key and close, so no connection is held while waiting for the provider.
    async with request.app.state.session_factory() as session:
        row = await service.find_api_key(session, user.email, provider)
    if row is None:
        raise NotFound(API_KEY_NOT_FOUND, code="api_key_not_found")
    try:
        status = await llm.route_status(
            provider,
            service.decrypt_api_key(row.key_ciphertext),
            RUNTIME_ROUTES[payload.runtime],
            base_url=row.base_url,
        )
    except LlmEndpointUnknown:
        status = None
    if status in (400, 422):
        return ApiKeyCheckRead(status="ok")
    if status in (404, 405):
        return ApiKeyCheckRead(status="missing")
    return ApiKeyCheckRead(status="unknown")


@router.delete("/{provider}", status_code=204)
async def delete_api_key(provider: Provider, session: Session, user: CurrentUser) -> None:
    await service.delete_api_key(session, user.email, provider)
