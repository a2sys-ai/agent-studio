# Fork

Fork continues a finished run from a chosen step with changed conditions.
It checks a cause found in the Trace without running everything from the start.
For example, if the agent seems to have failed because it never read the test output, a fork can add the instruction "check the failing tests first" at the step right after the test output, to see whether the result changes.

> Fork is currently only available for runs of mini-swe-agent and terminus-2.

```
Original run   start ── step 1 ── step 2 ── step 3 ── original result
                                  │
                                  └── apply change ── continue ── new result
```

Agent Studio re-runs the tool commands up to the chosen step in a fresh environment (replay) to rebuild the state of that moment, then applies the change.
The original run is kept. The fork runs and is graded as a new single-problem run.

## Running a fork

In a finished run, model calls (`llm`) with step information show **Fork here**.
A run cannot be forked while it is still running. To change a tool call, click **Fork here** on the model call (llm) that made it.
Model calls without step information, such as a conversation summary or a subagent call, have no button.

1. On the Trace tab of _GYM › Experiments › Analyzing results › Problem page_, select the model call (`llm`) of the step to continue from.
2. Click **Fork here**.

   ![Fork here](images/fork-here.png)

3. Under **Change**, choose **Unchanged**, **Change tool** or **Add message**. With **Change tool**, edit either **Call arguments (JSON)** or **Result (text the agent reads)**, not both. If the step has several calls, pick the call under **Target** first. Leave the model empty to use the original model. The model list shows only models of the original model's provider.

   ![Fork dialog](images/fork-dialog.png)

4. Click **Run fork**, then **Open fork run** to see the new run.

| Choice          | How it applies                                                                                                                                                                                                                                     | Example                                                          |
| --------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------- |
| **Unchanged**   | Keeps the conversation up to the chosen point and continues                                                                                                                                                                                        | Retry from the same point to see whether the result was chance   |
| **Change tool** | Editing only **Result (text the agent reads)** changes the text the agent reads without re-running the command; real files and grading stay as they were. Editing **Call arguments (JSON)** re-runs the command and continues with its real result | Make an error message clearer, or change `pytest` to `pytest -x` |
| **Add message** | Adds an instruction after the chosen step                                                                                                                                                                                                          | Tell the agent to check the failing test output first            |

- **Change tool** is not available on a step without tool calls. If both the call and the result are left as they were when **Run fork** is clicked, a message asks for one of them to be edited. To change nothing, choose **Unchanged**.
- Call arguments must be a JSON object, and the tool name cannot be changed. Otherwise "Call arguments must be a JSON object." shows.

A model change can go together with any choice above.
Changing only the model at the same point shows whether the model makes the difference.

## Checking the result

- In the Forks table on the problem page's Overview, check **Step**, **Change** (Unchanged, Tool result, Tool call, Message, Model), **Status** (queued, running, completed, failed), **Score** and **Differences**. If the status is failed, hovering over it shows why it stopped. Differences counts where the replay differed from the original record; it is not a score difference. Click a change to open the fork's problem page.

  ![Forks table](images/fork-list.png)

- The fork's problem page links back to the original trial and shows the branch point. In the Problems table of the repeat, forks are indented under their original task with a **fork** tag. Turn on **Original problems only** to hide them. Forks do not count toward the repeat's score or totals.

  ![Fork problem page](images/fork-problem.png)

- The start of a fork's Trace shows the original calls up to the branch point, dimmed and marked **Inherited from the original run**. Inherited calls do not count toward the token, cost and time totals or the failure count, and they cannot be forked again.
- A fork that changed a call or result, or added a message, gets a **Values the fork used at the branch point** row after the branch point. It shows the call and result the fork actually ran, and appears after the fork finishes.
- On the original problem's Trace tab, **Side by side** shows the original trial and a fork next to each other from the branch point on. Pick the fork for the right side from the list.
- A fork of a fork chains on from the original trial in order.

The replay and later model responses can differ from the original run, so even an **Unchanged** fork may not reproduce the original result.
To make sure the reproduction is exact, choose **Stop if replay results differ from the record (strict)**.
It is off by default and works only with mini-swe-agent.
Choosing it for a terminus-2 run rejects the fork.
Even with no difference in the replay, the model responses and final score after the fork point may not be the same.

## What can be forked

- Runs of mini-swe-agent and terminus-2 can be forked. For other agents, the fork dialog says the run cannot be continued.
- A run cannot be forked if the harness version or record format is not supported, or if records it needs, such as the original conversation, are missing. If the submission is rejected, the reason shows in red at the top of the fork dialog. If the fork stops while running, the top line of the fork's problem page shows "stopped" and the reason.
- Forking again from a fork made after a conversation summary is limited.
- To request a fork through the API, see _Calling the API › Requesting a fork_.
