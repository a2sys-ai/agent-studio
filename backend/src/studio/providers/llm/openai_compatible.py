"""Ask an LLM provider whether a key is valid, and read the models it offers."""

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from studio.core.metrics import record_external, ssl_context

# Official endpoints used when base_url is not given; other names always come with base_url.
# KNOWN_ENDPOINTS in the frontend SettingsPage mirrors this table; change both together.
DEFAULT_BASE_URLS: dict[str, str] = {
    "anthropic": "https://api.anthropic.com",
    "openai": "https://api.openai.com",
    "openrouter": "https://openrouter.ai/api",
}
# Hosts of the official addresses above, to spot registrations that go to them whatever the
# provider name. Some addresses, like public OpenRouter, are registered under other names too.
OFFICIAL_API_HOSTS = frozenset(urlsplit(url).hostname for url in DEFAULT_BASE_URLS.values())

# The OpenAI-compatible convention. Most gateways and vLLM list models at this path. Anthropic
# uses the same path and shape (`{"data": [{"id": …}]}`), with different headers.
MODELS_PATH = "/v1/models"

# litellm proxy's model info. A litellm-only path outside the OpenAI convention, so other
# endpoints answer 404. Gateway model prices and limits are read here (`LlmClient.model_infos`).
MODEL_INFO_PATH = "/v1/model/info"

# Public OpenRouter's key metadata lookup. Its model list needs no auth, so that path cannot tell
# whether a key is valid.
KEY_INFO_PATH = "/v1/key"

# Anthropic requires this version header on every request.
_ANTHROPIC_VERSION = "2023-06-01"

# Provider whose official API is not OpenAI-compatible. Takes the key as `x-api-key`, not bearer.
NATIVE_API_PROVIDER = "anthropic"

# Provider whose model list needs no auth, so the key cannot be checked there. It has a key
# metadata path instead (`validate_key`).
KEYLESS_LIST_PROVIDER = "openrouter"

# Limit for waiting on a model response. The default 10s list timeout cuts off long answers.
COMPLETION_TIMEOUT = 60.0


def model_host(provider: str, base_url: str | None) -> str:
    """The host name this registration calls models at, without port, path, scheme or trailing
    dot. Empty if unknown.

    harbor's allowlist takes no port or path, so code building network allowances uses this value.
    """
    return _written_host(provider, base_url).rstrip(".")


def host_ends_with_a_dot(provider: str, base_url: str | None) -> bool:
    """Whether this registration's address writes the host with a trailing dot. The agent calls it
    as written, which may not resolve through the dotless /etc/hosts entry."""
    return _written_host(provider, base_url).endswith(".")


def _written_host(provider: str, base_url: str | None) -> str:
    """The host name exactly as this registration wrote it, so both functions above share a rule."""
    url = base_url or DEFAULT_BASE_URLS.get(provider, "")
    return (urlsplit(url).hostname or "") if url else ""


def points_at_its_official_api(provider: str, base_url: str | None) -> bool:
    """Whether this registration's destination is that provider's official endpoint: an empty
    saved address, or the official address saved verbatim."""
    official = DEFAULT_BASE_URLS.get(provider)
    if official is None:
        return False
    # Saved values have no `/v1`, and the official addresses in the table have the same form.
    return not base_url or base_url.rstrip("/") == official


def points_at_openrouters_own_api(provider: str, base_url: str | None) -> bool:
    """Whether this registration's destination is public OpenRouter, decided by address, since a
    gateway can be registered under the name openrouter.

    Key validation, the screen's model list and a run's context window all use this, so the model
    picked on screen matches the one the agent calls. `_agent_sdk_provider` in `services/runs.py`
    makes the same decision with its own constants.
    """
    return provider == KEYLESS_LIST_PROVIDER and points_at_its_official_api(provider, base_url)


def points_at_anthropics_own_api(provider: str, base_url: str | None) -> bool:
    """Whether this registration's destination is Anthropic's official API, decided by address: a
    registration named `anthropic` may point at an OpenAI-compatible proxy that takes bearer
    tokens. The run side decides the same way (`start_run` in `services/runs.py`).
    """
    return provider == NATIVE_API_PROVIDER and points_at_its_official_api(provider, base_url)


def endpoint_of(provider: str, base_url: str | None) -> str | None:
    """The address to call this provider at: base_url, or the official endpoint when none was
    given, else None. Registration saves this value, so runs call the validated address."""
    return base_url or DEFAULT_BASE_URLS.get(provider)


class LlmProviderError(Exception):
    """The provider could not be reached or answered unexpectedly. Not a key problem."""


class LlmKeyRejected(LlmProviderError):
    """The provider rejected this key."""


class LlmEndpointUnknown(LlmProviderError):
    """The provider has no known official endpoint and no base_url."""


class LlmClient:
    """Checks keys and reads model lists. The only model call is `complete`, with the studio key.

    Lifespan creates one shared by all requests; base_url differs per call, so URLs are built each
    time.
    """

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._http = httpx.AsyncClient(transport=transport, timeout=timeout, verify=ssl_context())

    async def __aenter__(self) -> "LlmClient":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def validate_key(
        self, provider: str, api_key: str, *, base_url: str | None = None
    ) -> None:
        """LlmKeyRejected if the key is rejected, LlmProviderError for provider-side problems."""
        # The cheapest GET that needs auth. Public OpenRouter lists models without auth, so it uses
        # /v1/key; chosen by destination, so gateways named openrouter still validate.
        path = KEY_INFO_PATH if points_at_openrouters_own_api(provider, base_url) else MODELS_PATH
        await self._get(provider, api_key, path, base_url=base_url)

    async def list_models(
        self, provider: str, api_key: str, *, base_url: str | None = None
    ) -> list[str]:
        """Model ids this provider offers, from the path key validation uses. The convention has no
        prices."""
        return self._parsed(
            provider,
            await self._models_payload(provider, api_key, base_url=base_url),
            lambda body: [str(item["id"]) for item in body["data"]],
        )

    async def model_limits(
        self, provider: str, api_key: str, model: str, *, base_url: str | None = None
    ) -> "ModelLimits | None":
        """The model's context window and output cap from the official endpoint list, or None if
        not listed.

        The output cap is read as `max_tokens` only from Anthropic's official Models API, since
        `max_tokens` from other servers has no defined meaning; others use `max_output_tokens`.
        Gateway limits come from `model_infos`.
        """

        output_key = (
            "max_tokens"
            if points_at_anthropics_own_api(provider, base_url)
            else "max_output_tokens"
        )

        def read(body: dict) -> ModelLimits | None:
            for item in body["data"]:
                if str(item["id"]) == model:
                    return ModelLimits(
                        context_window=_tokens(item.get("max_input_tokens")),
                        max_output_tokens=_tokens(item.get(output_key)),
                    )
            return None

        return self._parsed(
            provider, await self._models_payload(provider, api_key, base_url=base_url), read
        )

    async def model_infos(
        self, provider: str, api_key: str, *, base_url: str | None = None
    ) -> "dict[str, ModelInfo]":
        """Token prices and limits per model the gateway shows this key, keyed by `model_name`.

        Reads litellm's model info path, which other endpoints lack (`LlmProviderError`); the first
        deployment of a name wins. Each entry's backend (`api_base`, `model`) is kept for runs that
        call a router directly.
        """

        def read(body: dict) -> dict[str, ModelInfo]:
            infos: dict[str, ModelInfo] = {}
            for item in body["data"]:
                info = item["model_info"]
                params = item.get("litellm_params") or {}
                backend_model = params.get("model")
                infos.setdefault(
                    str(item["model_name"]),
                    ModelInfo(
                        max_input_tokens=_tokens(info.get("max_input_tokens")),
                        max_output_tokens=_tokens(info.get("max_output_tokens")),
                        input_cost_per_token=_price(info.get("input_cost_per_token")),
                        output_cost_per_token=_price(info.get("output_cost_per_token")),
                        cache_read_cost_per_token=_price(info.get("cache_read_input_token_cost")),
                        cache_write_cost_per_token=_price(
                            info.get("cache_creation_input_token_cost")
                        ),
                        backend_host=urlsplit(str(params.get("api_base") or "")).hostname,
                        # Carries a litellm provider prefix, as in `hosted_vllm/<model>`. The
                        # name the backend puts in responses is what follows.
                        backend_model=(
                            str(backend_model).partition("/")[2] or str(backend_model)
                            if backend_model
                            else None
                        ),
                    ),
                )
            return infos

        response = await self._get(provider, api_key, MODEL_INFO_PATH, base_url=base_url)
        return self._parsed(provider, self._get_json(response), read)

    async def route_status(
        self, provider: str, api_key: str, path: str, *, base_url: str | None = None
    ) -> int | None:
        """Status code from POSTing an empty JSON body, or None if unreachable.

        If the path exists, body validation ends it with 400 or 422 without calling the model.
        Missing paths give 404 or 405. Callers decide what other codes mean."""
        root = endpoint_of(provider, base_url)
        if root is None:
            raise LlmEndpointUnknown(f"no endpoint known for {provider}")
        label = provider if provider in DEFAULT_BASE_URLS else "custom"
        started = time.perf_counter()
        try:
            response = await self._http.post(
                root.rstrip("/") + path, headers=self._headers(provider, api_key, base_url), json={}
            )
        except httpx.HTTPError:
            record_external(label, started, None)
            return None
        record_external(label, started, response)
        return response.status_code

    async def complete(
        self, base_url: str, api_key: str, model: str, messages: list[dict[str, str]]
    ) -> str:
        """One OpenAI-compatible chat completion answer. LlmProviderError if unreachable or
        malformed. `base_url` includes `/v1` (the `verifier_base_url` setting)."""
        return (await self.chat(base_url, api_key, model, messages)).text

    async def chat(
        self, base_url: str, api_key: str, model: str, messages: list[dict[str, str]]
    ) -> "Completion":
        """The answer and response `usage` for the same request as `complete`.

        For callers that must record tokens and cost."""
        started = time.perf_counter()
        try:
            response = await self._http.post(
                base_url.rstrip("/") + "/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json={"model": model, "messages": messages},
                timeout=COMPLETION_TIMEOUT,
            )
        except httpx.HTTPError as exc:
            record_external("custom", started, None)
            raise LlmProviderError(f"model unreachable: {exc}") from exc
        record_external("custom", started, response)
        if not response.is_success:
            raise LlmProviderError(f"HTTP {response.status_code} from the model")
        body = self._get_json(response)
        try:
            text = str(body["choices"][0]["message"]["content"] or "")
        except (KeyError, IndexError, TypeError) as exc:
            raise LlmProviderError(f"unexpected completion payload: {exc!r}") from exc
        # `choices` was read above, so body is a dict. Providers may omit `usage`.
        usage = body.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        return Completion(
            text=text,
            prompt_tokens=_count(usage.get("prompt_tokens")),
            completion_tokens=_count(usage.get("completion_tokens")),
            # Not in the OpenAI convention; litellm and OpenRouter put it in `usage.cost` (spans
            # read the same field: `providers/gcp/span.py`). Missing means unknown.
            cost_usd=_cost(usage.get("cost")),
        )

    @staticmethod
    def _headers(provider: str, api_key: str, base_url: str | None) -> dict[str, str]:
        # Chosen by destination, not name: a gateway registered as anthropic takes bearer tokens
        # and would refuse `x-api-key` alone.
        if points_at_anthropics_own_api(provider, base_url):
            return {"x-api-key": api_key, "anthropic-version": _ANTHROPIC_VERSION}
        return {"Authorization": f"Bearer {api_key}"}

    async def _models_payload(self, provider: str, api_key: str, *, base_url: str | None) -> dict:
        return self._get_json(await self._get(provider, api_key, MODELS_PATH, base_url=base_url))

    @staticmethod
    def _parsed(provider: str, body: dict, read: "Callable[[dict], Any]") -> Any:
        """Fold a malformed response into a provider-side problem (502). The whole read is wrapped,
        since per-item failures are the same kind."""
        try:
            return read(body)
        except (AttributeError, KeyError, TypeError) as exc:
            raise LlmProviderError(f"unexpected models payload from {provider}: {exc!r}") from exc

    async def _get(
        self, provider: str, api_key: str, path: str, *, base_url: str | None
    ) -> httpx.Response:
        root = endpoint_of(provider, base_url)
        if root is None:
            raise LlmEndpointUnknown(f"no endpoint known for {provider}")

        headers = self._headers(provider, api_key, base_url)

        # Destinations differ per call, so metrics are recorded here rather than by wrapping the
        # client. Names users add fold into custom so labels do not multiply.
        label = provider if provider in DEFAULT_BASE_URLS else "custom"
        started = time.perf_counter()
        try:
            response = await self._http.get(root.rstrip("/") + path, headers=headers)
        except httpx.HTTPError as exc:
            record_external(label, started, None)
            raise LlmProviderError(f"{provider} unreachable: {exc}") from exc
        record_external(label, started, response)

        if response.status_code in (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN):
            raise LlmKeyRejected(f"{provider} rejected the key")
        if not response.is_success:
            raise LlmProviderError(f"HTTP {response.status_code} from {provider}")
        return response

    @staticmethod
    def _get_json(response: httpx.Response) -> dict:
        try:
            return response.json()
        except ValueError as exc:
            raise LlmProviderError(f"response is not json: {exc}") from exc


@dataclass(frozen=True)
class Completion:
    """One chat completion answer and its response `usage`. Fields the response omits are None."""

    text: str
    prompt_tokens: int | None
    completion_tokens: int | None
    cost_usd: float | None


@dataclass(frozen=True)
class ModelLimits:
    """One model's token limits. Unknown fields are None.

    `context_window` is the server's limit on prompt plus output; how much to leave for output is
    decided per harness (`services/model_limits.py`). `max_output_tokens` is the per-response cap.
    """

    context_window: int | None
    max_output_tokens: int | None


@dataclass(frozen=True)
class ModelInfo:
    """Gateway model info the run uses. Unknown fields are None.

    A price of 0 is a value: a model the gateway lists at 0 differs from one with no price, so it
    is not folded into None (`_price`). A limit of 0 is unknown (`_tokens`).
    """

    max_input_tokens: int | None
    max_output_tokens: int | None
    input_cost_per_token: float | None
    output_cost_per_token: float | None
    cache_read_cost_per_token: float | None
    cache_write_cost_per_token: float | None
    # Host (lowercase) of the backend this entry calls, and the model name there. None if unknown.
    backend_host: str | None = None
    backend_model: str | None = None


def _price(value: object) -> float | None:
    """One price field. Treated as missing when unreadable."""
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _tokens(value: object) -> int | None:
    """Treat an unreadable window size, or 0 or less (upstream's placeholder), as missing; it alone
    does not block submission."""
    try:
        tokens = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return tokens if tokens > 0 else None


def _count(value: object) -> int | None:
    """One token count from usage. Missing when unreadable; 0 is a value."""
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return None


def _cost(value: object) -> float | None:
    """One cost field from usage. Unknown when unreadable, NaN or infinite, so one field does not
    lose the `complete` answer and NaN, which JSONB rejects, never reaches the record."""
    try:
        cost = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return None
    return cost if math.isfinite(cost) else None
