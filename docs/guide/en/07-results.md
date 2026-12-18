# Analyzing results

Analysis starts from the score and cost of a run and narrows down to the failed problems and where the agent went wrong.
The recommended order:

1. In the results of the whole run, check the spread between repeats and the tasks that always fail.
2. In a repeat's results, check the failed problems and their cause labels.
3. On the problem page, check the test results and why it failed.
4. In the Trace, find the step that looks like the cause, and check it with _GYM › Experiments › Fork_.

Each step has a section of the same name below.

Click a repeat in the Experiment's Runs table to open its results.
In the tabs at the top, **All · N repeats** shows every repeat of the run, and `#1`, `#2` each show one repeat.
Finished repeat tabs also show the score.

## Whole run results

The **All** tab gathers the repeats of one run, to show how stable the result is.

| Area                   | Shows                                                                                                                                                                                                       |
| ---------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| KPI                    | Mean success rate ± standard deviation across repeats with the lowest and highest, cost per repeat, tokens and duration                                                                                     |
| Condition              | Run conditions such as agent, commit, model and taskset. Run options are in the Agent options row; `default` if none were chosen                                                                            |
| Repeats                | Status and score of each repeat                                                                                                                                                                             |
| **Problems × repeats** | Whether each task passed in each repeat. Tasks with unstable results are listed first. **Export** saves this table and the Repeats table in one Excel (.xlsx) file, with only the rows of the chosen filter |

The filters of Problems × repeats split the tasks.

| Filter            | Meaning                                     | Next step                                                                                                                                   |
| ----------------- | ------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| **Flaky**         | Passed in some repeats and failed in others | The agent behaves unstably here. Compare the Trace of a passing and a failing repeat with _GYM › Experiments › Comparing results › Compare_ |
| **Always failed** | Failed in every repeat                      | A kind of problem the agent cannot solve. Find the cause in _GYM › Experiments › Analyzing results › Problem page_                          |
| **Always solved** | Passed in every repeat                      |                                                                                                                                             |

A stopped problem counts as not passed, so stopped repeats can make a task **Flaky** or **Always failed**.
For runs scored on a continuous scale, there are no filters; tasks whose reward differs most between repeats come first.

## Repeat results

A repeat tab shows the results of one execution.
While it runs, the values keep updating.

| Area                                | Shows                                                                                                                                                                                                                           |
| ----------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| KPI                                 | Score, cost, tokens and duration                                                                                                                                                                                                |
| Problem status                      | One cell per problem. Green is `resolved`, red `failed`, grey `stopped`, blue `running`, and a dashed cell is waiting (`queued`) or not run (`not run`). Hover over a cell for the task name and status                         |
| Why failed                          | The number of failed problems per cause label. Yellow bars are causes outside the agent (provider, environment, harness). Click a bar to filter the problem list by that cause                                                  |
| Problems                            | Status and result per task. Search by task or cause                                                                                                                                                                             |
| **Raw log · harness · infra layer** | The run log. It opens collapsed, or expanded when the run failed. While running it shows only recent lines; when done, the whole log. If the run has not started, it shows "The runner pod has not started yet" with the reason |

| Problem status | Meaning                                                                                                                                                               |
| -------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| resolved       | Graded with a full score                                                                                                                                              |
| failed         | Scored below full                                                                                                                                                     |
| stopped        | Ended before grading, so no score. It was not finished rather than not solved, so it is kept apart from `failed`. A trial stopped while running also shows as stopped |
| running        | Running                                                                                                                                                               |

- The score is divided by the number of tasks submitted, not the number graded. If 3 of 6 tasks were graded, it is out of 6. The **N / M resolved** at the head of Problem status counts graded problems only, so it can differ from the score when some problems were not graded.
- After every problem is graded, the repeat stays `running` while "Grading finished. Collecting artifacts." shows. The final status appears when collection ends.

### Repeats of continuous-score tasks

Datasets that give a continuous reward per task, such as ReviewBench, AlgoTune and SLDBench, show a Score instead of a Success rate.
The score is the sum of rewards divided by the number of tasks submitted.

- Values are shown per dataset. A 0\~1 range is multiplied by 100 (ReviewBench `45.8`), an unbounded speed-up is shown as `1.92×` (AlgoTune), and a -1\~1 range keeps its raw value (SLDBench `0.16`).
- The ⓘ next to Score explains the grading method, how it is aggregated and the range.
- Cell and bar colors follow the position in the range: green at 70% or more, red at 30% or less, yellow in between.
- Failures are not classified, so there is no Why failed and no Reward or Cause column in the problem list. The reason for a low reward is found in the Trace.

### Runs with several models

When different models handle different calls, as with a router, the values per handling model are also shown.
They appear only when two or more handling models were recorded. For now only terminus-2 and mini-swe-agent runs record the handling model.

- The Models table under the KPIs shows calls, share, input, cached input, output and cost per model. The share can be based on calls or on total tokens.
- The problem list gets a Models column. **All problems**, **Single model** and **Multiple models** above the list filter the problems.
- `Model not recorded` marks calls whose handling model is unknown. They are not included in the cost.

### Why problems failed

Cause labels are set by rules from facts in the run output.
A failure that matches no rule shows as `Cause not classified`.
Hover over a cause to see the recorded exception.

| Cause label       | When                                                                                                     | Recommended action                        |
| ----------------- | -------------------------------------------------------------------------------------------------------- | ----------------------------------------- |
| wrong fix         | Ended without an exception, but the tests failed                                                         | Fix the agent                             |
| budget exhausted  | Used up the time limit                                                                                   | Check the agent or the Timeout multiplier |
| provider error    | The model provider rejected the request                                                                  | Check the key and model settings          |
| memory exhausted  | The agent, or a command it ran, used up memory and was killed                                            | Make the agent use less memory            |
| disk exhausted    | Ended after going over the disk limit                                                                    | Make the agent use less disk              |
| environment error | The run environment failed: image build failure, not enough node resources, cluster disconnect and so on | Not the agent's fault; run again          |
| harness error     | An exception that matches none of the six above                                                          | Check the trial's exception message       |

## Problem page

Click a task in the problem list to open the record of one trial.
The top shows Reward, Duration, Cost, Tokens and Turns.
Under Reward is the number of tests passed (tests N / M passed). Duration, Cost and Turns also show the median of the same repeat.
**Prev** and **Next** move to the previous and next task of the same repeat.

| Tab      | Shows                                                                                                                                                                                                                                 |
| -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Overview | The Timeline and one sentence on how the trial ended, the Problem (the task text the agent got, `instruction.md`), the Trial (trial name, taskset, agent, model, provider, start time, exception), and the Forks made from this trial |
| Trace    | The agent's model calls and tool calls. See _GYM › Experiments › Analyzing results › Reading a Trace_                                                                                                                                 |
| Files    | The trial's output files. Test results are in the files under `verifier/`                                                                                                                                                             |

Click a bar in the Timeline to open the span of that part in the Trace tab.
For a running trial, the Trace refreshes every 10 seconds.

## Reading a Trace

A Trace records the agent's calls (spans) in order.
The left side lists the spans; the right side shows the selected span.
If forks were made from this trial, **Side by side** shows the original trial and a fork next to each other, and **This problem only** shows one trial.
The head of the Timeline at the top shows the time, number of spans, tokens, cache and total cost. Expand it to see every span on one time axis.

| Kind   | Content                                                                                        |
| ------ | ---------------------------------------------------------------------------------------------- |
| turn   | The handling of one prompt                                                                     |
| system | The system prompt sent to the model                                                            |
| user   | The task instruction, or a message a fork added                                                |
| step   | One loop iteration within a turn, grouping llm and tool spans. Older runs may not have it      |
| llm    | A model call: input, response, tokens, cost. Tools sent lists the tool names sent to the model |
| tool   | A tool call: arguments and result                                                              |

| Mark             | Meaning                                                                                                             |
| ---------------- | ------------------------------------------------------------------------------------------------------------------- |
| Red row, red dot | A failed call                                                                                                       |
| Red ↻            | A tool called again with the same arguments. The agent is repeating itself here; it also marks calls that succeeded |
| Orange row       | An llm response cut off by the output limit. The turn it belongs to is also shown in orange                         |

To find and read spans:

- **All**, **llm**, **tool** and **failed** above the list filter span kinds. **Collapse all** and **Expand all** fold or unfold the list.
- **Tree** and **Metrics** above the list switch views. **Metrics** compares Duration, Model time, Input, Cache, Output and Cost per step (or turn) in a table. A column header sorts the table, and the ↑↓ keys move between rows. The table helps find steps where time or cost piles up. Rows that called a subagent get a count like `subagent 2`, and if some call has no cost record, the Total cost starts with ≥.
- Select a turn or step to see **Time breakdown**, which splits the time between model calls and tools.
- The ↑ and ↓ buttons above the content move to the previous or next span. Click a section header to fold it; folded sections stay folded when another span is selected. Keeping only output open makes it easy to read results span after span.
- The tool_call_id of a tool span and the tool_calls id of an llm response link to each other's span.
- A very long span shows only its start and end; **Load all** loads the full text. Larger content is available through **Download problem data**.
- For a trial with two or more handling models, the model picker highlights one model's calls.
- Tokens and cost are recorded only on llm spans, so turns and steps do not count them twice.

A step that looks like the cause can be checked by changing conditions with _GYM › Experiments › Fork_.

### Trace download (`trajectory.json`)

**Download run data** and **Download problem data** (_GYM › Experiments › Analyzing results › Managing runs_) put each trial's files in a ZIP. Each trial folder holds `agent/trajectory.json` when the agent's harness records one.
It is the trial's full record in the ATIF format: every step the agent took, in order, with its message, the model's reasoning, the tool calls and their results, and the tokens.
The Trace shows the same record on screen. The file allows the agent's actions to be evaluated outside Agent Studio, for example by comparing trials with a script or having another model review them.

| Key | Content |
| --- | --- |
| `schema_version` | ATIF version of the file |
| `session_id` | ID of the run session |
| `agent.name`, `agent.version`, `agent.model_name` | The agent and the model it used |
| `steps[]` | The steps in order. `source` is `system` (system prompt), `user` (task instruction) or `agent` (an agent action) |
| `steps[].message` | The system prompt, the task instruction, or the agent's stated analysis and plan |
| `steps[].timestamp` | When the step ended (ISO 8601, UTC) |
| `steps[].model_name` | The model called in the step |
| `steps[].reasoning_content` | The model's reasoning, when recorded |
| `steps[].tool_calls[]` | Tool calls requested: `tool_call_id`, `function_name`, `arguments` |
| `steps[].observation.results[]` | Tool results: `source_call_id` (the matching `tool_call_id`) and `content` (raw output, or the error message for a malformed response) |
| `steps[].metrics` | Tokens of the step: `prompt_tokens`, `completion_tokens`, `cached_tokens` |
| `final_metrics` | Totals: `total_prompt_tokens`, `total_completion_tokens`, `total_cached_tokens` |

Tool names, tool argument fields and everything under `extra` differ by agent and are not described here.

## Managing runs

| Where                                    | Action                                                                                                                                                                                   |
| ---------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Stop**                                 | Stops a running test. On the tab of a running repeat it stops that repeat; on the **All** tab or the tab of a finished repeat it stops every running repeat of the run. Records are kept |
| More actions (⋯) › **Download run data** | Downloads the whole run as a ZIP. **Download problem data** on the problem page downloads one problem                                                                                    |
| More actions (⋯) › **Delete**            | On the **All** tab it deletes the run; on a repeat tab, **Delete #N** deletes that repeat. Run records are deleted and this cannot be undone. Output files in storage are kept           |
| **Edit** in the tag line under the title | Edits tags. With no tags, **+ Tag** shows instead. **Save** saves and **Cancel** discards                                                                                                |

The ZIP contains:

- `manifest.json` at the root (run name, agent, commit, model, dataset, start time), and one folder per trial with its output files and `spans.json`.
- From the **All** tab, one folder per repeat: `repeat-1/`, `repeat-2/`. If the repeats together have more than 50 trials, the **All** tab cannot download them, and each repeat is downloaded from its own tab. If one repeat has more than 50 trials, problems are downloaded one by one with **Download problem data** on the problem page.
- Files that are not text, or could not be read, are not put in the ZIP; their paths are listed in `manifest.json`.
- If the download fails, a request id is shown. It should be included in any request for help.

To run again, see _GYM › Experiments › Running › Running again_.
