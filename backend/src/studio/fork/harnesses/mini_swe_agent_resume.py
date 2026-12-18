"""Continuation entry point run by mini-swe-agent's own python inside the container.

It imports `minisweagent`, so the host never imports it.

Input JSON fields:

- `config`: the original record's `info.config` (agent, model and environment settings and
  their class paths).
- `model_name`: the model to continue with.
- `messages`: the original messages up to the fork point, with edits applied.
- `n_calls`, `cost`: model calls and cost up to the fork point, so step and cost limits apply as
  in the original run.
- `run_point`: if true, first run the calls of the last assistant message (an edited tool call).
- `outputs`: replay output to insert as the result of the last assistant message's calls
  instead of running them, for a fork-point step without a result message (DefaultAgent's
  finishing step); otherwise null.
- `append`: a user message to send after that, or null.
- `task`: the task instruction.

To reuse mini-swe-agent's `run()` loop, the messages it adds first are replaced with the messages
up to the fork point, and the edited call runs in the first `step()`.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from typing import Any


def _class(path: str) -> Any:
    module, _, name = path.rpartition(".")
    return getattr(importlib.import_module(module), name)


def main(payload_path: str) -> None:
    payload = json.loads(Path(payload_path).read_text())
    config = payload["config"]
    model = _class(config["model_type"])(
        **(config["model"] | {"model_name": payload["model_name"]})
    )
    env = _class(config["environment_type"])(**config["environment"])
    base = _class(config["agent_type"])

    class Resumed(base):  # type: ignore[misc, valid-type]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._prefix: list[dict] | None = payload["messages"]
            self._run_point: bool = payload["run_point"]
            self._outputs: list[dict] | None = payload["outputs"]

        def add_messages(self, *messages: dict) -> list[dict]:
            if self._prefix is None:
                return super().add_messages(*messages)
            self.messages = self._prefix
            self._prefix = None
            self.n_calls = payload["n_calls"]
            self.cost = payload["cost"]
            return []

        def serialize(self, *extra_dicts: dict) -> dict:
            # The original class, so forking this record again builds the same class.
            data = super().serialize(*extra_dicts)
            data["info"]["config"]["agent_type"] = config["agent_type"]
            return data

        def step(self) -> list[dict]:
            if not self._run_point and self._outputs is None:
                return super().step()
            if self._run_point:
                added = self.execute_actions(self.messages[-1])
            else:
                # Replay already ran the calls; add the results in mini-swe-agent's own shape.
                added = self.add_messages(
                    *self.model.format_observation_messages(
                        self.messages[-1], self._outputs, self.get_template_vars()
                    )
                )
            self._run_point, self._outputs = False, None
            if payload["append"] is not None:
                user = self.model.format_message(role="user", content=payload["append"])
                added += self.add_messages(user)
            return added

    agent = Resumed(model, env, **config["agent"])
    agent.run(payload["task"])


if __name__ == "__main__":
    main(sys.argv[1])
