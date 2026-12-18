import httpx
import pytest

from studio.providers.llm.openrouter import OpenRouterClient, OpenRouterError

MODELS = {
    "data": [
        {
            "id": "google/gemini-2.5-flash-lite",
            "pricing": {"prompt": "0.0000001", "completion": "0.0000004"},
            "context_length": 1048576,
        },
        {"id": "openrouter/free-model", "pricing": {"prompt": "0", "completion": "0"}},
    ]
}


def _client(handler) -> OpenRouterClient:
    return OpenRouterClient(transport=httpx.MockTransport(handler))


async def test_list_models_returns_ids_with_the_price_per_million_tokens():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/models"
        return httpx.Response(200, json=MODELS)

    async with _client(handler) as openrouter:
        models = await openrouter.list_models()

    assert [model.id for model in models] == [
        "google/gemini-2.5-flash-lite",
        "openrouter/free-model",
    ]
    # The response prices per token; the screen reads per million tokens.
    assert models[0].prompt_usd_per_million == pytest.approx(0.1)
    assert models[0].completion_usd_per_million == pytest.approx(0.4)
    # 0 means free, which differs from no price (None).
    assert models[1].prompt_usd_per_million == 0


async def test_list_models_carries_the_context_window():
    """Without this value the agent sends no `usage_update`, so cost and tool and compaction counts
    never arrive. This is the only place that knows it."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=MODELS)

    async with _client(handler) as openrouter:
        models = await openrouter.list_models()

    assert models[0].context_tokens == 1048576
    # Some models do not report it; filling 0 would make a model with no window.
    assert models[1].context_tokens is None


async def test_list_models_reads_the_limits_of_the_primary_provider():
    """The fixture's model-level `context_length` is larger than its `top_provider` value, which is
    the one to use. Trimmed from the `qwen/qwen3.8-27b` entry of the public API."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "qwen/qwen3.8-27b",
                        "context_length": 1000000,
                        "top_provider": {
                            "context_length": 262144,
                            "max_completion_tokens": 235929,
                            "is_moderated": False,
                        },
                    }
                ]
            },
        )

    async with _client(handler) as openrouter:
        models = await openrouter.list_models()

    assert models[0].context_tokens == 262144
    assert models[0].max_output_tokens == 235929


async def test_list_models_treats_a_zero_limit_as_unknown():
    """A 0 in an unknown field would make the harness read a window of 0. `_tokens` is the one
    place that filters 0."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "vendor/zero",
                        "context_length": 0,
                        "top_provider": {"context_length": 0, "max_completion_tokens": 0},
                    }
                ]
            },
        )

    async with _client(handler) as openrouter:
        models = await openrouter.list_models()

    assert (models[0].context_tokens, models[0].max_output_tokens) == (None, None)


async def test_list_models_falls_back_to_the_model_window_without_a_primary_provider_value():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=MODELS)

    async with _client(handler) as openrouter:
        models = await openrouter.list_models()

    # Entries without `top_provider` use the model-level value, and the output limit is unknown.
    assert models[0].context_tokens == 1048576
    assert models[0].max_output_tokens is None


async def test_a_model_without_a_price_keeps_its_place_in_the_list():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "vendor/unpriced"}]})

    async with _client(handler) as openrouter:
        models = await openrouter.list_models()

    # One missing price does not discard the whole list.
    assert models[0].id == "vendor/unpriced"
    assert models[0].prompt_usd_per_million is None


async def test_a_malformed_payload_raises_an_openrouter_error():
    def handler(_request: httpx.Request) -> httpx.Response:
        # A 200 without id. A malformed shape must still raise an exception that maps to 502.
        return httpx.Response(200, json={"data": [{"name": "no id here"}]})

    async with _client(handler) as openrouter:
        with pytest.raises(OpenRouterError):
            await openrouter.list_models()


async def test_a_data_element_that_is_not_a_mapping_raises_an_openrouter_error():
    def handler(_request: httpx.Request) -> httpx.Response:
        # A 200 with non-dict entries raises AttributeError on `.get`, which must also map to 502:
        # an upstream shape is no reason for us to return 500.
        return httpx.Response(200, json={"data": ["google/gemini-2.5-flash-lite"]})

    async with _client(handler) as openrouter:
        with pytest.raises(OpenRouterError):
            await openrouter.list_models()


async def test_a_server_error_raises_an_openrouter_error():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="upstream down")

    async with _client(handler) as openrouter:
        with pytest.raises(OpenRouterError):
            await openrouter.list_models()


async def test_a_transport_failure_raises_an_openrouter_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host", request=request)

    async with _client(handler) as openrouter:
        with pytest.raises(OpenRouterError):
            await openrouter.list_models()
