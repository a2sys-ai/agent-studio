"""A minimal ACP agent that works on a task with one tool, `run_shell`.

It follows the contract in `docs/acp-agent-repo.md`: the model comes from `AGENT_MODEL`,
`AGENT_API_KEY` and `AGENT_BASE_URL` (any OpenAI-compatible chat completions API), commands run in
the client's terminal, and every step is reported as ACP session updates so the trace shows the
model replies and tool calls. Standard library only besides the ACP library.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import urllib.request
from typing import Any

from acp import (
    PROTOCOL_VERSION,
    Agent,
    InitializeResponse,
    NewSessionResponse,
    PromptResponse,
    run_agent,
    start_tool_call,
    update_agent_message_text,
    update_tool_call,
)
from acp.interfaces import Client
from acp.schema import AgentCapabilities, Implementation, Usage

SYSTEM_PROMPT = (
    "You are an agent working in a Linux shell. Use the run_shell tool to inspect and change "
    "files in the working directory until the task is done. When it is done, reply with a short "
    "summary and no tool call."
)
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "run_shell",
            "description": "Run a shell command in the working directory and return its output.",
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        },
    }
]
MAX_STEPS = int(os.environ.get("SHELL_AGENT_MAX_STEPS", "30"))
OUTPUT_LIMIT = 20_000


def _chat(messages: list[dict[str, Any]]) -> dict[str, Any]:
    """One chat completions call to the Run's model."""
    request = urllib.request.Request(
        os.environ["AGENT_BASE_URL"].rstrip("/") + "/chat/completions",
        data=json.dumps(
            {"model": os.environ["AGENT_MODEL"], "messages": messages, "tools": TOOLS}
        ).encode(),
        headers={
            "Authorization": f"Bearer {os.environ['AGENT_API_KEY']}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=600) as response:  # noqa: S310 - configured URL
        return json.load(response)


class ShellAgent(Agent):
    _conn: Client

    def __init__(self) -> None:
        self._cwd: dict[str, str] = {}

    def on_connect(self, conn: Client) -> None:
        self._conn = conn

    async def initialize(self, protocol_version: int, **kwargs: Any) -> InitializeResponse:
        return InitializeResponse(
            protocol_version=PROTOCOL_VERSION,
            agent_capabilities=AgentCapabilities(),
            agent_info=Implementation(name="shell-agent", title="Shell agent", version="0.1.0"),
        )

    async def new_session(self, cwd: str, **kwargs: Any) -> NewSessionResponse:
        session_id = str(len(self._cwd))
        self._cwd[session_id] = cwd
        return NewSessionResponse(session_id=session_id)

    async def _run_shell(self, session_id: str, command: str) -> str:
        """Run the command in the client's terminal, in the session's working directory."""
        terminal = await self._conn.create_terminal(
            session_id,
            "sh",
            args=["-c", command],
            cwd=self._cwd.get(session_id),
            output_byte_limit=OUTPUT_LIMIT,
        )
        try:
            exited = await self._conn.wait_for_terminal_exit(session_id, terminal.terminal_id)
            output = await self._conn.terminal_output(session_id, terminal.terminal_id)
        finally:
            await self._conn.release_terminal(session_id, terminal.terminal_id)
        return f"{output.output}\n[exit code: {exited.exit_code}]"

    async def prompt(self, session_id: str, prompt: list[Any], **kwargs: Any) -> PromptResponse:
        task = "".join(getattr(block, "text", "") for block in prompt)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": task},
        ]
        totals = {"input": 0, "output": 0, "cached": 0}
        # A response without usage makes the totals unknown, and 0 would claim a free run.
        counted = True
        for _ in range(MAX_STEPS):
            response = await asyncio.to_thread(_chat, messages)
            usage = response.get("usage") or {}
            if usage.get("prompt_tokens") is None or usage.get("completion_tokens") is None:
                counted = False
            totals["input"] += usage.get("prompt_tokens") or 0
            totals["output"] += usage.get("completion_tokens") or 0
            details = usage.get("prompt_tokens_details") or {}
            totals["cached"] += details.get("cached_tokens") or 0
            message = response["choices"][0]["message"]
            messages.append(message)
            # The step's reply goes out before its tool calls, so the trace keeps them together.
            if message.get("content"):
                await self._conn.session_update(
                    session_id, update_agent_message_text(message["content"])
                )
            calls = message.get("tool_calls") or []
            if not calls:
                break
            for call in calls:
                arguments = json.loads(call["function"].get("arguments") or "{}")
                await self._conn.session_update(
                    session_id,
                    start_tool_call(
                        call["id"],
                        "run_shell",
                        kind="execute",
                        status="in_progress",
                        raw_input=arguments,
                    ),
                )
                output = await self._run_shell(session_id, str(arguments.get("command", "")))
                await self._conn.session_update(
                    session_id,
                    update_tool_call(call["id"], status="completed", raw_output=output),
                )
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": output})
        return PromptResponse(
            stop_reason="end_turn",
            usage=Usage(
                input_tokens=totals["input"],
                output_tokens=totals["output"],
                cached_read_tokens=totals["cached"],
                total_tokens=totals["input"] + totals["output"],
            )
            if counted
            else None,
        )


def main() -> None:
    print(f"shell-agent: model {os.environ.get('AGENT_MODEL')}", file=sys.stderr)
    asyncio.run(run_agent(ShellAgent()))


if __name__ == "__main__":
    main()
