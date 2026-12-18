# Running

Running executes an agent version with a model on a taskset.
One combination of agent version and model is a run. Each execution of the same run is a repeat.

1. Click **Add runs** at the top right of the Experiment. Opened from the agent details, the agent is already selected. In an Experiment made with **Use in New Experiment** in _GYM › Datasets_, the taskset is already selected.
2. Choose the agents and versions, the models and what to run. The sections below explain each field.
3. Check the runs and repeats to be created in the summary at the bottom, then click **Start**.

The **Models** list only shows models of providers the user has an API key for.
With no key at all, opening **Add runs** shows the **No API key registered** dialog, and **Go to Settings** opens the page where one is added.
Keys are added in _Settings › User Settings › API Keys_.

![No API key registered](images/no-api-key.png)

When every run has started, the dialog closes and the top of Overview shows "Started N Runs with M repeats."
If an error happens while submitting, submission stops there and shows the runs already created and where it stopped.
Runs already created keep running.
If the submission is rejected, the result dialog shows why.
If it says "Not enough concurrency is left.", **Concurrent trials** has to be lowered to the value shown before submitting again. If it says "Could not reach the run server.", the submission can be retried after a moment.

## Choosing agents and versions

1. Click **+ Add agents** under Agent · version. The agents added to the Experiment are listed.
2. Select agents and click **Apply**. Clicking outside the list or pressing Esc discards the change.
3. Each selected agent gets a row. Pick its version on the row. The × at the end of the row drops the agent.

| Runtime type       | How to pick the version                                                                                                                                                                                                                                                                                                                                                                                 |
| ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Uses a repository  | Pick a commit of the agent's branch under Commit. The commit is recorded with the run, so after a code change, a new commit has to be pushed and picked, or the result will not include the change.     The list shows the 20 most recent commits; **Older commits…** loads the next 20, so only the latest 40 can be picked. Opened with **Duplicate**, the original run's commit is added to the list |
| Installs a version | Pick from the version list. It shows the versions used in the Experiment and the latest version Agent Studio has checked, marked `(latest)`. For a version not in the list, choose **Enter version…** and type it, like `1.14.0`                                                                                                                                                                        |
| Other              | The tag of the run image sets the version, so there is nothing to pick                                                                                                                                                                                                                                                                                                                                  |

- An agent is fixed to its branch, so a commit that is not on that branch cannot be submitted.
- prime-agent has no checked versions. A version must be typed; it cannot be submitted empty.

### Run options

Click the settings icon at the right of an agent row to open that agent's run options.
The icon appears only when the runtime takes options. The number next to it counts the options changed from their defaults.
The chosen values show when hovering over the icon, and in the agent row of the summary. After the run, they are recorded in the Agent options row of the run's Condition.

- Only the options the chosen version accepts are shown. The ⓘ next to each name shows which versions accept the option.
- Empty fields run with the runtime default. When the default is known, it shows like `Default (0)`.
- A non-number in a number field, or a decimal in an integer field, shows an error under the field, turns the settings icon red and disables **Start**.
- If the version changes and some values are not accepted by the new version, those values are removed and a notice shows for 5 seconds. The same goes for values copied with **Duplicate**.
- If a version newer than the latest one Agent Studio has checked is entered, a note says the version is not verified, and the options follow the latest checked version.
- If LiteLLM does not pass an option to the chosen model (for example `reasoning_effort` or `temperature` of terminus-2), a warning shows under the field and in the summary. It does not block the submission, and the chosen value is still recorded.
- Values are kept in run records, so secrets must not be entered.

## Choosing what to run

| Field                  | Content                                                                                                                                                                                                                                                        | Limits                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| ---------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Models**             | The model to call. Prices are per 1M tokens. For a model not in the list, type `provider/model`                                                                                                                                                                | Required. Only models of providers with a key are listed, and typed names must also use a provider with a key                                                                                                                                                                                                                                                                                                                                                  |
| **Taskset**            | The taskset to run. Picking it sets the dataset, version and tasks. Defaults to the taskset this Experiment used last. Opened with **Duplicate**, it defaults to the original run's taskset (or the one the Experiment used last if the original run has none) | Only published tasksets are listed. Hidden or archived tasksets show only to Admins, and only when the Experiment used it last or the dialog was opened with **Duplicate**. When there is no default, or the default taskset is hidden from a Member, both a plain **Add runs** and **Duplicate** pick the first published taskset (by dataset, then name). With no taskset to pick, **Start** is disabled, so the taskset should be checked before submitting |
| **Repeats**            | How many repeats to run per run. To get a verdict in _GYM › Experiments › Comparing results_, at least 5 repeats are needed                                                                                                                                    | Up to 10 repeats are created at once                                                                                                                                                                                                                                                                                                                                                                                                                           |
| **Concurrent trials**  | How many trials run at the same time. More is faster but spends money faster. Defaults to 4. The summary shows this submission's share and what is left of the concurrency limit                                                                               | Up to 16 per repeat. The concurrency limit is separate: each repeat counts its trials plus one runner. If too little is left, the value to lower to is shown and submission is blocked. If lowering trials is not enough, the summary asks for fewer repeats, agents or models                                                                                                                                                                                 |
| **Timeout multiplier** | Multiplies the time limits each task sets in `task.toml` for running the agent, grading, setup and building the environment                                                                                                                                    | Defaults to 1.0. Must be greater than 0                                                                                                                                                                                                                                                                                                                                                                                                                        |
| **Tags**               | Labels for finding runs later. Press Enter to add one; the × on a tag removes it                                                                                                                                                                               | Up to 10 per run, each up to 40 characters. Leading and trailing spaces are removed, letters are lowercased and spaces become `-` (`Sweep A` → `sweep-a`)                                                                                                                                                                                                                                                                                                      |

- Tasksets that use a model for grading, such as ReviewBench, are graded by the model Agent Studio sets. Scores are only comparable with the same grading model, so it cannot be picked on screen. The grading model used is recorded in the run information.

## Running several conditions at once

- Select several models with **+ Add models** to create runs that differ only in the model. Models of different providers can go together. The same model cannot be picked twice; **Repeats** runs one model several times.
- Select several agents with **+ Add agents** to create runs that differ only in agent and version. Run options are set per agent. On screen each agent can have only one row; submitting one agent with different versions or options together requires the API (_Calling the API_).
- The number of runs is agents × models, and the repeats created are runs × Repeats. Over 10, the summary shows a notice and **Start** is disabled.
- Repeats are created in turn. With models A and B and Repeats 2, the order is A #1, B #1, A #2, B #2, so if submission stops halfway, every model still has a similar number of repeats.
- A run is named by agent, version (the first 7 characters of a commit) and model, like `mini-swe-agent @ 1.14.0 · gpt-5.2`, so runs can be told apart by name in the Runs table.
- If any model has no key, a prime-agent has no version, or an agent does not accept an option, no run is created at all.
- Runs that use the same provider at the same time may slow down because of rate limits.

## Running again

- **Duplicate** under More actions (⋯) on a run's results opens **Add runs** filled with the original agent, version, options and target. The model, taskset, Repeats, Concurrent trials, Timeout multiplier and tags are filled in too, and the run starts from the beginning. To continue from a given step instead, see _GYM › Experiments › Fork_.
- **Add repeat** under More actions (⋯) adds one repeat to the same run. A run can have up to 10 repeats.
