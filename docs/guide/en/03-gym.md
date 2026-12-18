# GYM

GYM is the workspace for evaluating agents and measuring their performance.
A change to a prompt, a tool or a model is judged by its success rate on the same benchmark problems, rather than on a few examples.
For each failed problem, GYM records the cause and every step the agent took, so the point of failure can be found and the next fix decided.

GYM provides:

- The difference in success rate before and after a change, between models or between agents, and whether that difference exceeds the variation between repeats
- The cause of each failed problem, with the full record of the agent's model calls and tool calls (Trace)
- A re-run from a chosen step with one condition changed, to confirm a suspected cause (Fork)

| Feature             | Description                                                                      |
| ------------------- | -------------------------------------------------------------------------------- |
| _GYM › Datasets_    | Selects the set of problems (taskset) to evaluate on. Only Admins build tasksets |
| _GYM › Experiments_ | Runs agents on a taskset, then analyzes and compares the results                 |

Results can be compared only when they were run on the same taskset, so the taskset should be chosen before the first run.
For a first evaluation, see _Getting started_.
