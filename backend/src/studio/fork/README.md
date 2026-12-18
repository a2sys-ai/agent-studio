# fork

The engine behind the Fork feature (package `studio.fork`); [Fork](../../../../docs/guide/en/08-fork.md) in the user guide shows it on screen.
A fork replays a finished trial up to a chosen step in a new sandbox, optionally changes a tool call, a tool result or the model, or adds a user message after that step, and runs the agent again from there.
The package does not import the rest of `studio`, because the runner image ships it without the backend; `test_boundary.py` checks that.

| File or folder | What it holds |
|---|---|
| `spec.py`, `trajectory.py`, `plan.py` | The fork request, the recorded steps, and which of them to replay |
| `replay.py`, `record.py` | Replay of the recorded calls, and the record a fork leaves |
| `harnesses/` | Harness adapters that can be forked: mini-swe-agent and terminus-2 |
| `environment.py` | What the engine needs from the container it runs in; `harbor/agents/fork_environment.py` implements it |
| `backend/tests/unit/fork/` | Tests, with recorded trial fixtures in `fixtures/` |

The backend uses the package to check a fork request, and the runner image built from `harbor/Dockerfile` copies it in to run the fork.
Only the terminus-2 adapter uses Harbor, which the backend does not install.

Run these from the repository root:

```sh
make test-fork       # tests, with Harbor and mini-swe-agent installed
make lint-backend    # ruff
```
