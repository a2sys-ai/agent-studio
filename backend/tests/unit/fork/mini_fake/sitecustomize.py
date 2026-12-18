"""Fakes only the model call in the mini-swe-agent resume tests.

Loaded through `PYTHONPATH`. Records each sent message to `MINI_FAKE_RECORD` and answers with one
finish command. It records the prepared copy, so fields the class drops before sending show.
"""

import json
import os

if os.environ.get("MINI_FAKE_RECORD"):
    from minisweagent.models import litellm_model

    FINISH = "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"

    def query(self, messages, **kwargs):
        with open(os.environ["MINI_FAKE_RECORD"], "a") as record:
            sent = self._prepare_messages_for_api(messages)
            entry = {"model": self.config.model_name, "messages": sent}
            record.write(json.dumps(entry, ensure_ascii=False) + "\n")
        call = {
            "id": f"fake-{len(messages)}",
            "type": "function",
            "function": {"name": "bash", "arguments": json.dumps({"command": FINISH})},
        }
        return {
            "role": "assistant",
            "content": "끝낸다",
            "tool_calls": [call],
            "extra": {
                "actions": [{"command": FINISH, "tool_call_id": call["id"]}],
                "cost": 0.0,
                "timestamp": 0.0,
            },
        }

    litellm_model.LitellmModel.query = query
