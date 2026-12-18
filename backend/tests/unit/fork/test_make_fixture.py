"""The task text does not survive in a fixture, not even as a key."""

import json

from make_fixture import scrub


def test_mini_swe_agent_wrapper_keeps_the_exit_code():
    observation = json.dumps({"returncode": 2, "output": "과제 글"})

    inner = json.loads(scrub({"content": observation})["content"])

    assert inner["returncode"] == 2
    assert inner["output"] != "과제 글"


def test_other_json_output_is_replaced_whole():
    """JSON printed by a command can carry the task text in its keys too."""
    output = json.dumps({"과제 글": 1})

    assert "과제 글" not in scrub({"content": output})["content"]
