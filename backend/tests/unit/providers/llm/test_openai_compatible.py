import httpx
import pytest

from studio.providers.llm.openai_compatible import (
    Completion,
    LlmClient,
    LlmEndpointUnknown,
    LlmKeyRejected,
    LlmProviderError,
    ModelInfo,
    ModelLimits,
    host_ends_with_a_dot,
    model_host,
)


def _recorder() -> tuple:
    """A handler that records the request as is; tests assert only the fields they care about."""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["x-api-key"] = request.headers.get("x-api-key")
        seen["authorization"] = request.headers.get("authorization")
        return httpx.Response(200, json={"data": []})

    return handler, seen


async def _validate(handler, provider: str, api_key: str, *, base_url: str | None = None) -> None:
    async with LlmClient(transport=httpx.MockTransport(handler)) as llm:
        await llm.validate_key(provider, api_key, base_url=base_url)


async def test_anthropic_sends_the_key_in_its_own_header():
    handler, seen = _recorder()

    await _validate(handler, "anthropic", "sk-ant-x")

    assert seen["url"] == "https://api.anthropic.com/v1/models"
    assert seen["x-api-key"] == "sk-ant-x"
    assert seen["authorization"] is None


async def test_anthropics_name_on_a_gateway_address_sends_a_bearer_token():
    """Pick headers by destination, not name. A registration may put the address of an
    OpenAI-compatible gateway serving Claude under that name, and that destination takes a bearer
    token.

    Sending only `x-api-key` by name would make the gateway reject the request as unauthenticated,
    leaving no way to create that registration, while the run side accepts the same destination, so
    users would lose the place to fix it (`start_run` in `services/runs.py`)."""
    handler, seen = _recorder()

    await _validate(handler, "anthropic", "sk-gw-x", base_url="https://gateway.invalid")

    assert seen["url"] == "https://gateway.invalid/v1/models"
    assert seen["authorization"] == "Bearer sk-gw-x"
    assert seen["x-api-key"] is None


async def test_anthropics_own_address_written_out_still_sends_its_own_header():
    """The settings screen's Base URL placeholder is that official address, so it can be saved as
    is. Same destination, so it must get the same headers as a registration without an address."""
    handler, seen = _recorder()

    await _validate(handler, "anthropic", "sk-ant-x", base_url="https://api.anthropic.com")

    assert seen["x-api-key"] == "sk-ant-x"
    assert seen["authorization"] is None


async def test_openai_sends_a_bearer_token():
    handler, seen = _recorder()

    await _validate(handler, "openai", "sk-x")

    assert seen["url"] == "https://api.openai.com/v1/models"
    assert seen["authorization"] == "Bearer sk-x"


async def test_openrouter_checks_the_key_endpoint():
    handler, seen = _recorder()

    await _validate(handler, "openrouter", "sk-or-x")

    assert seen["url"] == "https://openrouter.ai/api/v1/key"


async def test_openrouters_name_on_a_gateway_address_is_validated_by_its_model_list():
    """The validation path is also chosen by destination, not name. Sending registrations with a
    gateway address under that name to `/v1/key` would admit only gateways serving that path, and
    four paths depend on that registration (model list, window size, and the name and address
    given to the SDK).

    Gateways offer only the OpenAI-compatible protocol, where the list path doubles as the auth
    check."""
    handler, seen = _recorder()

    await _validate(handler, "openrouter", "sk-gw-x", base_url="https://gateway.invalid")

    assert seen["url"] == "https://gateway.invalid/v1/models"


async def test_openrouters_own_address_written_out_still_checks_the_key_endpoint():
    """The settings screen's Base URL placeholder is that official address. Same destination, so it
    must take the same path as a registration without an address: public openrouter's list is open
    without auth, so that path cannot tell whether the key is alive."""
    handler, seen = _recorder()

    await _validate(handler, "openrouter", "sk-or-x", base_url="https://openrouter.ai/api")

    assert seen["url"] == "https://openrouter.ai/api/v1/key"


async def test_a_custom_provider_is_validated_as_openai_compatible():
    """Unknown providers are treated as OpenAI-compatible endpoints such as a self-hosted proxy or
    vLLM."""
    handler, seen = _recorder()

    await _validate(handler, "example-proxy", "sk-x", base_url="https://llm-proxy.example.com/")

    # A doubled trailing slash would make //v1 and break proxy routing.
    assert seen["url"] == "https://llm-proxy.example.com/v1/models"
    assert seen["authorization"] == "Bearer sk-x"


async def test_a_custom_provider_without_a_base_url_cannot_be_validated():
    handler, _ = _recorder()

    with pytest.raises(LlmEndpointUnknown):
        await _validate(handler, "example-proxy", "sk-x")


async def test_base_url_overrides_the_official_endpoint():
    handler, seen = _recorder()

    await _validate(handler, "openai", "sk-x", base_url="https://llm-proxy.example.com/openai/")

    assert seen["url"] == "https://llm-proxy.example.com/openai/v1/models"


@pytest.mark.parametrize("status", [401, 403])
async def test_an_unauthorized_answer_means_the_key_is_rejected(status):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": "invalid key"})

    with pytest.raises(LlmKeyRejected):
        await _validate(handler, "openai", "sk-bad")


async def test_a_server_error_is_the_providers_problem_not_the_keys():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    with pytest.raises(LlmProviderError) as excinfo:
        await _validate(handler, "openai", "sk-x")

    assert not isinstance(excinfo.value, LlmKeyRejected)


async def test_an_unreachable_provider_raises_the_same_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns failure")

    with pytest.raises(LlmProviderError) as excinfo:
        await _validate(handler, "openai", "sk-x")

    assert not isinstance(excinfo.value, LlmKeyRejected)


async def _list(handler, provider: str, api_key: str = "sk-x", *, base_url: str | None = None):
    async with LlmClient(transport=httpx.MockTransport(handler)) as llm:
        return await llm.list_models(provider, api_key, base_url=base_url)


async def test_list_models_reads_the_openai_compatible_shape():
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.openai.com/v1/models"
        assert request.headers["authorization"] == "Bearer sk-x"
        return httpx.Response(
            200,
            json={"object": "list", "data": [{"id": "gpt-5.6-terra"}, {"id": "gpt-5.6-sol-pro"}]},
        )

    assert await _list(handler, "openai") == ["gpt-5.6-terra", "gpt-5.6-sol-pro"]


async def test_list_models_follows_a_custom_base_url_and_anthropic_headers():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["x-api-key"] = request.headers.get("x-api-key")
        return httpx.Response(200, json={"data": [{"id": "claude-sonnet-5"}]})

    assert await _list(handler, "anthropic", "sk-ant-x") == ["claude-sonnet-5"]
    assert seen["x-api-key"] == "sk-ant-x"

    assert await _list(handler, "example-proxy", base_url="https://llm-proxy.example.com") == [
        "claude-sonnet-5"
    ]
    assert seen["url"] == "https://llm-proxy.example.com/v1/models"


async def test_list_models_rejects_a_dead_key_apart_from_a_provider_failure():
    def dead(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "invalid key"})

    def down(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="upstream down")

    with pytest.raises(LlmKeyRejected):
        await _list(dead, "openai")
    with pytest.raises(LlmProviderError):
        await _list(down, "openai")


async def test_list_models_raises_on_a_payload_that_is_not_the_convention():
    def malformed(_request: httpx.Request) -> httpx.Response:
        # A 200 without id. A response that is not OpenAI-compatible must still raise an exception
        # that maps to 502.
        return httpx.Response(200, json={"models": ["gpt-5.6-terra"]})

    def not_json(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>ok</html>")

    with pytest.raises(LlmProviderError):
        await _list(malformed, "openai")
    with pytest.raises(LlmProviderError):
        await _list(not_json, "openai")


async def test_list_models_needs_an_endpoint_for_an_unknown_provider():
    def handler(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("called a provider we have no endpoint for")

    with pytest.raises(LlmEndpointUnknown):
        await _list(handler, "example-proxy")


async def _limits(handler, provider: str, model: str, *, base_url: str | None = None):
    async with LlmClient(transport=httpx.MockTransport(handler)) as llm:
        return await llm.model_limits(provider, "sk-x", model, base_url=base_url)


# The OpenAI protocol has no limits; the litellm proxy adds them to entries, and for models with
# unknown values the field is missing. The output limit is what a litellm 1.93.0 gateway reported
# for `upstage/solar-pro4`.
def _proxy(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "object": "list",
            "data": [
                {
                    "id": "solar-pro4",
                    "object": "model",
                    "max_input_tokens": 524288,
                    "max_output_tokens": 131072,
                },
                {"id": "glm", "object": "model"},
            ],
        },
    )


async def test_model_limits_reads_the_limits_the_proxy_adds():
    assert await _limits(_proxy, "openai", "solar-pro4") == ModelLimits(
        context_window=524288, max_output_tokens=131072
    )


async def test_model_limits_are_unknown_when_the_model_omits_them():
    """Self-served models look like this unless set in the gateway config (`example/*`)."""
    assert await _limits(_proxy, "openai", "glm") == ModelLimits(
        context_window=None, max_output_tokens=None
    )


async def test_model_limits_treat_a_zero_limit_as_unknown():
    """`_tokens` is the one place that filters 0; without it `AGENT_CONTEXT_SIZE="0"` would end up
    in the example."""

    def zero(_request: httpx.Request) -> httpx.Response:
        item = {"id": "zero", "object": "model", "max_input_tokens": 0, "max_output_tokens": -1}
        return httpx.Response(200, json={"data": [item]})

    assert await _limits(zero, "openai", "zero") == ModelLimits(
        context_window=None, max_output_tokens=None
    )


async def test_model_limits_read_the_output_limit_anthropic_names_max_tokens():
    """Anthropic's Models API carries the output limit as `max_tokens` (API docs, "List Models")."""

    def anthropic(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.anthropic.com"
        item = {"id": "claude-x", "max_input_tokens": 200000, "max_tokens": 64000}
        return httpx.Response(200, json={"data": [item]})

    assert await _limits(anthropic, "anthropic", "claude-x") == ModelLimits(
        context_window=200000, max_output_tokens=64000
    )


async def test_model_limits_do_not_read_max_tokens_from_other_servers():
    """Other OpenAI-compatible servers give `max_tokens` no fixed meaning, so it is not read as the
    output limit."""

    def gateway(_request: httpx.Request) -> httpx.Response:
        item = {"id": "m", "max_input_tokens": 200000, "max_tokens": 64000}
        return httpx.Response(200, json={"data": [item]})

    assert await _limits(gateway, "openai", "m") == ModelLimits(
        context_window=200000, max_output_tokens=None
    )


async def test_model_limits_are_none_when_the_model_is_not_listed():
    """When the screen cannot read the list it falls back to manual entry, so names missing from
    the list are submitted as is.

    That must end with no window size; a mismatched name comparison would pick up another model's
    window, which the agent would read as its own limit."""
    assert await _limits(_proxy, "openai", "solar-pro4-turbo") is None


async def test_model_limits_raises_on_a_payload_that_is_not_the_convention():
    """A 200 with one entry outside the protocol; leaking it would cut submission with 500, not
    502."""

    def item_without_id(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"object": "model"}]})

    def item_that_is_not_an_object(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": ["solar-pro4"]})

    with pytest.raises(LlmProviderError):
        await _limits(item_without_id, "openai", "solar-pro4")
    with pytest.raises(LlmProviderError):
        await _limits(item_that_is_not_an_object, "openai", "solar-pro4")


async def _model_infos(handler):
    async with LlmClient(transport=httpx.MockTransport(handler)) as llm:
        return await llm.model_infos("litellm", "sk-x", base_url="https://gateway.invalid")


def _entry(name: str, **model_info) -> dict:
    return {"model_name": name, "litellm_params": {"model": "openai/x"}, "model_info": model_info}


# Trimmed from the model info route of a litellm 1.105.1 gateway. Unknown fields are null.
def _info_route(request: httpx.Request) -> httpx.Response:
    assert request.url.path == "/v1/model/info"
    return httpx.Response(
        200,
        json={
            "data": [
                _entry(
                    "upstage/solar-pro4",
                    max_input_tokens=524288,
                    max_output_tokens=131072,
                    max_tokens=None,
                    input_cost_per_token=3e-07,
                    output_cost_per_token=1.2e-06,
                    cache_read_input_token_cost=6e-08,
                    cache_creation_input_token_cost=None,
                ),
                _entry(
                    "example/glm-5.3-flash",
                    max_input_tokens=1048576,
                    max_output_tokens=1048576,
                    input_cost_per_token=0.0,
                    output_cost_per_token=0.0,
                    cache_read_input_token_cost=0.0,
                ),
                _entry(
                    "example/glm-5.3-flash-b200",
                    max_input_tokens=None,
                    max_output_tokens=None,
                    input_cost_per_token=None,
                    output_cost_per_token=None,
                ),
                _entry("example/glm-5.3-flash-b200", max_input_tokens=4096),
            ]
        },
    )


async def test_model_infos_reads_the_limits_and_prices_of_every_model():
    """Limits are only in `model_info` of the model info route; the model list gives only ids."""
    infos = await _model_infos(_info_route)

    assert infos["upstage/solar-pro4"] == ModelInfo(
        max_input_tokens=524288,
        max_output_tokens=131072,
        input_cost_per_token=3e-07,
        output_cost_per_token=1.2e-06,
        cache_read_cost_per_token=6e-08,
        cache_write_cost_per_token=None,
        backend_model="x",
    )


async def test_model_infos_reads_the_backend_each_entry_calls():
    """An entry's `litellm_params` is the backend it calls, read as the host and the model name
    without its provider prefix."""

    def route(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "model_name": "router-lab/slimwise-p0",
                        "litellm_params": {
                            "model": "hosted_vllm/slimwise-p0",
                            "api_base": "http://Router.Example.Internal:30080/v1",
                        },
                        "model_info": {},
                    }
                ]
            },
        )

    info = (await _model_infos(route))["router-lab/slimwise-p0"]

    assert (info.backend_host, info.backend_model) == (
        "router.example.internal",
        "slimwise-p0",
    )


async def test_model_infos_keeps_a_zero_price_apart_from_an_unknown_one():
    """A price written as 0 is a value, an unwritten one is unknown. With two entries of the same
    deployment name, the first is used."""
    infos = await _model_infos(_info_route)

    assert infos["example/glm-5.3-flash"].input_cost_per_token == 0.0
    assert infos["example/glm-5.3-flash"].output_cost_per_token == 0.0
    assert infos["example/glm-5.3-flash-b200"] == ModelInfo(
        None, None, None, None, None, None, backend_model="x"
    )


async def test_model_infos_raises_where_the_route_does_not_exist():
    """A litellm-only route, so other endpoints return 404, which the caller folds into no value."""

    def not_litellm(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    with pytest.raises(LlmProviderError):
        await _model_infos(not_litellm)


async def test_list_models_raises_when_an_item_is_not_the_convention():
    """Per-entry failures must raise the same exception in the list lookup, which maps to 502."""

    def item_without_id(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"object": "model"}]})

    with pytest.raises(LlmProviderError):
        await _list(item_without_id, "openai")


@pytest.mark.parametrize(
    ("provider", "base_url", "host"),
    [
        ("litellm", "https://litellm.internal.example.com", "litellm.internal.example.com"),
        # harbor's allowed hosts take no port or path, so keep only the host name.
        ("litellm", "https://Gateway.Invalid:8443/proxy/v1", "gateway.invalid"),
        # A trailing dot is the same name; the comparison and the pod's `hostAliases` use the name
        # without it.
        ("vllm", "http://router.invalid.:30080/", "router.invalid"),
        # A registration saved without an address goes to the official endpoint.
        ("openai", None, "api.openai.com"),
        ("openrouter", "", "openrouter.ai"),
        # A name without a known official address and no address has nowhere to call.
        ("litellm", None, ""),
    ],
)
def test_model_host_is_the_bare_host_the_registration_calls(provider, base_url, host):
    assert model_host(provider, base_url) == host


@pytest.mark.parametrize(
    ("provider", "base_url", "dotted"),
    [
        ("vllm", "http://router.invalid.:30080/", True),
        ("vllm", "http://router.invalid:30080/", False),
        # The official address of a registration saved without one has no trailing dot.
        ("openai", None, False),
    ],
)
def test_host_ends_with_a_dot_reads_the_host_as_written(provider, base_url, dotted):
    assert host_ends_with_a_dot(provider, base_url) is dotted


def _completion(body: dict) -> httpx.MockTransport:
    return httpx.MockTransport(lambda _request: httpx.Response(200, json=body))


ANSWER = {"choices": [{"message": {"content": "답"}}]}


async def test_chat_reads_the_usage_beside_the_answer():
    body = {**ANSWER, "usage": {"prompt_tokens": 12, "completion_tokens": 3, "cost": 0.0004}}
    async with LlmClient(transport=_completion(body)) as llm:
        done = await llm.chat("https://gw/v1", "k", "m", [{"role": "user", "content": "q"}])
        text = await llm.complete("https://gw/v1", "k", "m", [{"role": "user", "content": "q"}])

    assert done == Completion(text="답", prompt_tokens=12, completion_tokens=3, cost_usd=0.0004)
    # Existing callers get only the reply text.
    assert text == "답"


async def test_chat_leaves_what_the_usage_omits_unknown():
    body = {**ANSWER, "usage": {"prompt_tokens": 12, "completion_tokens": 3}}
    async with LlmClient(transport=_completion(body)) as llm:
        without_cost = await llm.chat("https://gw/v1", "k", "m", [])
    async with LlmClient(transport=_completion(ANSWER)) as llm:
        without_usage = await llm.chat("https://gw/v1", "k", "m", [])

    assert (without_cost.prompt_tokens, without_cost.cost_usd) == (12, None)
    assert without_usage == Completion(
        text="답", prompt_tokens=None, completion_tokens=None, cost_usd=None
    )


async def test_chat_leaves_unreadable_usage_numbers_unknown():
    # Python's json reads 1e999 as inf, which httpx cannot send, so the body is given as text.
    raw = (
        '{"choices": [{"message": {"content": "답"}}], '
        '"usage": {"prompt_tokens": 1e999, "completion_tokens": 3, "cost": ' + "9" * 400 + "}}"
    )
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, content=raw.encode()))
    async with LlmClient(transport=transport) as llm:
        done = await llm.chat("https://gw/v1", "k", "m", [])

    assert (done.text, done.prompt_tokens, done.cost_usd) == ("답", None, None)


async def test_chat_leaves_a_nan_cost_unknown():
    body = {**ANSWER, "usage": {"cost": "NaN"}}
    async with LlmClient(transport=_completion(body)) as llm:
        done = await llm.chat("https://gw/v1", "k", "m", [])

    assert done.cost_usd is None
