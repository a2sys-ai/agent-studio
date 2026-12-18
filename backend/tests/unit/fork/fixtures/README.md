# Fork test fixtures

These are ATIF trajectories of real trials, with their text removed by `make_fixture.py`.
The step order, the number and ids of calls, tool names, the pairing of observations with calls, and exit codes are kept as recorded.
Commands, output, model text, prompts and model names are placeholders that hold the length and a hash of the original.
This keeps task files and the solutions models wrote out of the repository.

| File | Harness | Result | Source (run, trial) |
|---|---|---|---|
| `terminus-2-success.json` | terminus-2 | reward 1 | `run-20261007-125447-96f22d`, `log-summary-date-ranges__Lmg66qP` |
| `terminus-2-failure.json` | terminus-2 | reward 0 | `run-20261007-125447-96f22d`, `winning-avg-corewars__8twhYM7` |
| `mini-swe-agent-success.json` | mini-swe-agent | reward 1 | `run-20260926-132425-e02e4e`, `break-filter-js-from-html__iuNCwHq` |
| `mini-swe-agent-failure.json` | mini-swe-agent | reward 0 | `run-20260916-051912-c2faac`, `cancel-async-tasks__FLLJsKR` |
| `mini-swe-agent-success.native.json` | mini-swe-agent | reward 1 | `agent/mini-swe-agent.trajectory.json` of the same trial as the success fixture above |
| `mini-swe-agent-failure.native.json` | mini-swe-agent | reward 0 | `agent/mini-swe-agent.trajectory.json` of the same trial as the failure fixture above |

The tasks come from Terminal-Bench 2.0.
To make a fixture again, run this in `backend/tests/unit/fork` with the trial's `agent/trajectory.json`, followed by its `trajectory.cont-N.json` parts in order if it has any:

    python3 make_fixture.py fixtures/<name>.json <trajectory.json> [trajectory.cont-1.json ...]

A `.native.json` file is mini-swe-agent's own record, stripped with the same command.
The same original text becomes the same placeholder, so the observations in the ATIF fixture still pair with the tool messages in the native record.
To keep them paired, make both files with the same `make_fixture.py`.
