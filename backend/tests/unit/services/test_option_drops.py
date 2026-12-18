"""Run options LiteLLM drops depending on the model (`services/option_drops.py`)."""

import pytest
from fastapi.testclient import TestClient

from studio.main import create_app
from studio.services.option_drops import LITELLM_VERSION, installed_litellm_version, option_drops
from studio.services.runs import RUNTIMES

TERMINUS = RUNTIMES["terminus-2"]
CHOSEN = {"reasoning_effort": "high", "temperature": 0.3, "max_turns": 5}


def test_the_server_reads_the_litellm_the_runner_installs():
    """A different version would split this decision from the real call. The runner-side pin is
    checked by `harbor/test_runtime_table.py`."""
    assert installed_litellm_version() == LITELLM_VERSION


@pytest.mark.parametrize(
    ("sent", "dropped"),
    [
        # LiteLLM passes options to a gateway as is; the gateway decides whether to use them.
        ("litellm_proxy/glm-5.2", []),
        ("openai/gpt-4o", ["reasoning_effort"]),
        ("openai/gpt-5", ["temperature"]),
        # Sent as `thinking` instead of `reasoning_effort`; not dropped.
        ("anthropic/claude-sonnet-4-5", []),
    ],
)
def test_option_drops_follow_the_model_litellm_receives(sent, dropped):
    """Whether an option drops depends on the provider and model, not the runtime. Options that do
    not pass through LiteLLM in the runner (`max_turns`) are not checked."""
    assert option_drops(TERMINUS, {"chosen": sent}, CHOSEN) == {"chosen": dropped}


def test_option_drops_say_nothing_about_a_model_litellm_cannot_read():
    """A non-blocking warning, so models it cannot evaluate get none."""
    assert option_drops(TERMINUS, {"odd": "no-such-provider"}, CHOSEN) == {"odd": []}


def test_option_drops_keep_the_other_options_when_one_value_cannot_be_read(monkeypatch):
    """An exception for one value keeps the warnings for the model's other options."""
    import litellm.utils

    real = litellm.utils.get_optional_params

    def picky(**kwargs):
        if "temperature" in kwargs:
            raise ValueError("unreadable temperature")
        return real(**kwargs)

    monkeypatch.setattr(litellm.utils, "get_optional_params", picky)

    assert option_drops(TERMINUS, {"chosen": "openai/gpt-4o"}, CHOSEN) == {
        "chosen": ["reasoning_effort"]
    }


def test_option_drops_route_names_each_submitted_model():
    """The screen asks by the submitted model name and gets answers keyed by it; an unknown runtime
    is 404."""
    with TestClient(create_app()) as client:
        known = client.post(
            "/api/runtimes/terminus-2/option-drops",
            json={"models": ["openai/gpt-4o"], "agent_options": CHOSEN},
        )
        unknown = client.post(
            "/api/runtimes/nope/option-drops",
            json={"models": ["openai/gpt-4o"], "agent_options": CHOSEN},
        )

    assert known.status_code == 200, known.text
    assert known.json() == {"drops": {"openai/gpt-4o": ["reasoning_effort"]}}
    assert unknown.status_code == 404
