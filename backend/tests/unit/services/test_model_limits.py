import pytest

from studio.providers.llm.openai_compatible import ModelLimits
from studio.services import model_limits

UNKNOWN = ModelLimits(context_window=None, max_output_tokens=None)


@pytest.mark.parametrize(
    ("limits", "model_info"),
    [
        # The window size passes as is; the harness's own rule (Terminus-2's 8000 summary
        # reserve) handles the output share.
        (ModelLimits(context_window=16000, max_output_tokens=None), {"max_input_tokens": 16000}),
        (
            ModelLimits(context_window=1048576, max_output_tokens=131072),
            {"max_input_tokens": 1048576, "max_output_tokens": 131072},
        ),
        (ModelLimits(context_window=None, max_output_tokens=8192), {"max_output_tokens": 8192}),
        (UNKNOWN, None),
    ],
)
def test_litellm_harnesses_get_the_whole_window_as_model_info(limits, model_info):
    """Small windows pass as is too. OpenHands discards 0 as falsy, and Terminus-2 would
    summarize every turn."""
    for binding in (model_limits.TERMINUS_2, model_limits.OPENHANDS):
        assert binding.apply(limits).kwargs == {"model_info": model_info}


@pytest.mark.parametrize(
    "binding",
    [
        model_limits.TERMINUS_2,
        model_limits.OPENHANDS,
        model_limits.MODELS_JSON,
        model_limits.OPENCLAW,
        model_limits.CODEX,
        model_limits.HERMES,
    ],
)
def test_a_binding_names_its_kwargs_even_when_it_knows_nothing(binding):
    """Unknown fields are included with value None. A fork that changed the model clears the
    original model's value through that key, and `harbor/test_runtime_table.py` checks the
    adapter accepts it."""
    bound = binding.apply(UNKNOWN)

    assert bound.kwargs
    assert all(value is None for value in bound.kwargs.values())
    assert model_limits.unknown(binding, UNKNOWN) == binding.reads


def test_agent_sdk_gets_the_window_as_its_env():
    bound = model_limits.AGENT_SDK.apply(ModelLimits(context_window=90112, max_output_tokens=None))

    assert bound.env == {"AGENT_CONTEXT_SIZE": "90112"}
    assert model_limits.AGENT_SDK.apply(UNKNOWN).env == {}


def test_openclaw_keeps_the_string_form_it_received_before():
    bound = model_limits.OPENCLAW.apply(ModelLimits(context_window=None, max_output_tokens=65536))

    assert bound.kwargs == {"max_output_tokens": "65536"}


def test_claude_code_gets_the_window_as_its_env():
    bound = model_limits.CLAUDE_CODE.apply(
        ModelLimits(context_window=90112, max_output_tokens=None)
    )

    assert bound.env == {"CLAUDE_CODE_MAX_CONTEXT_TOKENS": "90112"}
    assert model_limits.CLAUDE_CODE.apply(UNKNOWN).env == {}
