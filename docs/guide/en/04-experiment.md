# Experiments

An Experiment is the workspace for evaluating agents under different settings, collecting their run records and rerunning tests with other settings.
For example, to see whether a prompt change raises the Terminal-Bench success rate, an Experiment runs the agent versions being compared on the same taskset.

![Experiments](images/experiments.png)

| Stage             | Purpose                                                                                                                                       | Section                                 |
| ----------------- | --------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------- |
| Adding agents     | Fixing the code under test (repository, branch) and its runtime, so every run uses the same agent                                             | _GYM › Experiments › Adding agents_     |
| Running           | Measuring the success rate for each agent version, model and taskset, with repeats of the same condition to tell real differences from chance | _GYM › Experiments › Running_           |
| Analyzing results | Finding the failed problems and their causes, and deciding what to fix next                                                                   | _GYM › Experiments › Analyzing results_ |
| Fork              | Running again from a suspected step with one condition changed, to confirm the cause                                                          | _GYM › Experiments › Fork_              |
| Comparing results | Deciding whether a difference exceeds the variation between repeats, and whether to keep the change                                           | _GYM › Experiments › Comparing results_ |

## Finding an Experiment

In the Experiments list, **All** shows every Experiment. **Mine** shows the Experiments the user owns or has submitted runs to.
Filter by Taskset, and search by name, owner or description.
Click a row to open the Experiment.

| Column   | Shows                                                                                                |
| -------- | ---------------------------------------------------------------------------------------------------- |
| Owner    | The owner. A number such as `+2` counts the other users who submitted runs                           |
| Models   | The models used in its runs. The first two show, and a number such as `+2` counts the rest           |
| Runs     | The number of runs, agents, repeats and failed repeats                                               |
| Best     | The highest run average on the most-used taskset                                                     |
| Cost     | The total cost                                                                                       |
| Activity | While running: the number running and queued, and the progress. Otherwise: when the last run started |

Click the Experiment, Runs, Best, Cost or Activity header to sort by that column.
By default, running Experiments come first, then the most recent.

## Creating an Experiment

![New Experiment](images/new-experiment.png)

1. In Experiments, click **New Experiment**.
2. Fill in the fields and click **Create**. The new Experiment opens.
3. Add agents and submit runs. See _GYM › Experiments › Adding agents_ and _GYM › Experiments › Running_.

| Field           | Content                                                       | Limits                                                                            |
| --------------- | ------------------------------------------------------------- | --------------------------------------------------------------------------------- |
| **Name**        | The Experiment name                                           | Required, up to 200 characters. Must differ from other Experiments, ignoring case |
| **Description** | The goal of the evaluation. Shown in the list and on Overview | Optional, up to 2000 characters                                                   |

The name and description can be changed with **Settings** at the top right of the Experiment.

The first Admin account set at install time comes with a Sample experiment.
It holds the `sample-terminus-2` agent, which needs no repository, and the `sample-fix-git` taskset with one Terminal-Bench 2.0 task. It can be run with **Add runs** right away, without adding an agent, once an API key is added in _Settings › User Settings › API Keys_.

## Checking progress

![Experiment](images/experiment.png)

The top of the Experiment shows the owner, the number of runs and repeats, and the progress.
If other users have submitted runs, the owner shows as `and N others`.
The tabs are Overview, Compare (_GYM › Experiments › Comparing results › Compare_), History (_GYM › Experiments › Comparing results › History_) and Access (_GYM › Experiments › Sharing_).

The Overview tab shows how each agent scores and what is running.

| Area              | Shows                                                                                                                                                                                                                                                                                                            |
| ----------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Best by agent** | Agents ranked by the repeat average of their best run on the selected taskset. A faint band shows ± standard deviation, and clicking an agent opens its best run. The top 10 agents and the user's own agents are shown; **Show all** expands the list. Agents with no finished run on the taskset are not shown |
| **Running now**   | Repeats in progress and the number of problems finished. Click a row to open its results. Queued repeats are grouped separately                                                                                                                                                                                  |
| Agents            | Each agent's runtime, Source (`repo@branch`), latest 3 versions run, repeats, runs and failed repeats. Click a name to open _GYM › Experiments › Adding agents › Agent details_                                                                                                                                  |
| Runs              | The list of repeats, most recently started first. Click a row to open _GYM › Experiments › Analyzing results_                                                                                                                                                                                                    |

To find and group repeats in the Runs table:

- Search by agent, commit, user or tag.
- Filter by Status, Agent, Model, Taskset and Tag. The Agent, Model and Taskset filters appear when there are two or more values to pick from; the Tag filter appears when some run has a tag. **Clear filters** removes all filters.
- **Group by condition** puts the repeats of one run on one row, with the number of repeats, the status mix, the mean success rate ± standard deviation of finished repeats, and the average cost per repeat.
- **Hide failed** hides `failed` and `stopped` repeats. It is not shown while grouping.
- `#2 / 3` after a run name means the second of the run's three repeats.

| Status    | Meaning                                                                                                              |
| --------- | -------------------------------------------------------------------------------------------------------------------- |
| queued    | Waiting to run. The Experiment screen refreshes the status every 30 seconds                                          |
| running   | Running                                                                                                              |
| completed | Finished. A score of 0 still counts as completed                                                                     |
| failed    | An error stopped the run before it could be graded                                                                   |
| stopped   | Stopped by the user, or stopped on its own because the API key budget or the user budget ran out, or the key expired |

## Notifications

When a run the user submitted finishes or stops, a notification appears on the bell at the top of the screen.
Opening the bell marks all notifications as read. Click an item to go to its run.
If a run stopped on its own, the notification gives the reason.
If the key budget ran out or the key expired, the key has to be replaced or its budget raised before running again. If the user budget ran out, an Admin has to raise it.

## Sharing

The visibility and Editors are set on the Access tab.

![Access](images/access.png)

| Visibility | Who can view                                                                         | Who can add runs and change settings |
| ---------- | ------------------------------------------------------------------------------------ | ------------------------------------ |
| Public     | Everyone signed in                                                                   | The owner and Editors                |
| Private    | The owner and Editors. Other users do not see it in lists, comparisons or statistics | The owner and Editors                |

- Editors can also delete runs that other users added.
- Only the owner can delete the Experiment or change the visibility and Editors. An Admin has every owner permission.
- A Viewer cannot be an Editor; their role has to be changed to Member or higher first. An Experiment can have up to 50 Editors.
- Users who are not the owner or an Editor see a note at the top of the Experiment asking them to request Editor access from the owner, with **View Access**.

## Deleting

Click **Delete** to see how many runs, repeats, forks, agent links and reports will be deleted, and how many agents are kept.
Confirm to delete the Experiment with its runs, agent links and reports. This cannot be undone.

- Agents no other Experiment uses are deleted too. Agents used by another Experiment are kept.
- Output files in storage are kept.
- If any repeat has not finished, the dialog shows "Some runs have not finished. Stop the runs first." and **Delete** is disabled. The runs have to finish or be stopped before the Experiment can be deleted.
