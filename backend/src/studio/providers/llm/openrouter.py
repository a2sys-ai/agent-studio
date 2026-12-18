"""The model list OpenRouter serves from its own API, filling the experiment form's Model combobox.

Proxied rather than stored, since the route needs no key and new models show up on their own.
"""

from dataclasses import dataclass

import httpx

from studio.core.metrics import MeteredAsyncClient

API_BASE_URL = "https://openrouter.ai/api/v1"

# Prices in the response are per token; the screen reads them per million tokens, converted only
# here.
TOKENS_PER_UNIT = 1_000_000


class OpenRouterError(Exception):
    """OpenRouter could not be reached, or the response was not what we expected."""


@dataclass(frozen=True, slots=True)
class LlmModel:
    """One model. The provider name prefixed to `id` is the model name passed to harbor."""

    id: str
    # 0 for free models, None for models without a price. The screen draws them differently.
    prompt_usd_per_million: float | None
    completion_usd_per_million: float | None
    # Context window size and output limit, passed to the harness at run submission
    # (`services/model_limits.py`). Unused by the screen. None for models that do not report them.
    context_tokens: int | None
    max_output_tokens: int | None


class OpenRouterClient:
    """A client with one call, the model list. It uses no key, since that route is open."""

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._http = MeteredAsyncClient(
            "openrouter",
            base_url=API_BASE_URL,
            transport=transport,
            timeout=timeout,
        )

    async def __aenter__(self) -> "OpenRouterClient":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def list_models(self) -> list[LlmModel]:
        """Every selectable model, in the order upstream returned them."""
        try:
            response = await self._http.get("/models")
        except httpx.HTTPError as exc:
            raise OpenRouterError(f"openrouter unreachable: {exc}") from exc

        if response.status_code != httpx.codes.OK:
            raise OpenRouterError(f"HTTP {response.status_code} on /models")

        try:
            body = response.json()
            return [_model(item) for item in body["data"]]
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            # A malformed 200 is also on OpenRouter's side, so it must be a 502, not a 500.
            raise OpenRouterError(f"unexpected models payload: {exc!r}") from exc


def _model(item: dict) -> LlmModel:
    """One list item. Limits are read from `top_provider` first, which OpenRouter's docs define as
    the primary provider's values; another endpoint serving a request may differ."""
    pricing = item.get("pricing") or {}
    top = item.get("top_provider") or {}
    return LlmModel(
        id=item["id"],
        prompt_usd_per_million=_per_million(pricing.get("prompt")),
        completion_usd_per_million=_per_million(pricing.get("completion")),
        context_tokens=_tokens(top.get("context_length")) or _tokens(item.get("context_length")),
        max_output_tokens=_tokens(top.get("max_completion_tokens")),
    )


def _tokens(value: object) -> int | None:
    """A window size that cannot be read, or is 0 or less (upstream's placeholder), counts as
    missing; it is no reason to drop the list."""
    try:
        tokens = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return tokens if tokens > 0 else None


def _per_million(rate: object) -> float | None:
    """Prices come as strings. Unreadable values count as missing, not a reason to drop the list."""
    try:
        return float(rate) * TOKENS_PER_UNIT  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
