# Comparing results

Comparing results run on the same taskset shows whether a change really is an improvement.
The Compare tab compares runs, and the History tab follows one agent's score across commits.

## Compare

The Compare tab puts the runs of one taskset in the Summary table and compares the selected runs with the Baseline.

1. Choose a taskset at the top. At first, the latest 6 runs are selected.
2. On the run to use as the reference, open ⋯ and choose **Set as baseline**. By default the Baseline is the top run.
3. Read the verdict in the Success column.

The verdict comes from a 95% interval on the difference in success rate from the Baseline.

| Verdict   | Meaning                                                                                |
| --------- | -------------------------------------------------------------------------------------- |
| Better    | The whole interval is above the Baseline                                               |
| Worse     | The whole interval is below the Baseline                                               |
| Uncertain | The interval includes 0. This does not mean they are equal; more repeats can settle it |

With fewer than 5 repeats, with different task lists or attempts per task between repeats, or when all repeats of one run have the same success rate, no interval is computed and only the difference is shown. A task where every trial on either side ended with an error before grading is left out of the comparison. If the two runs have no tasks left in common, no difference is shown either.
Runs that need a verdict should have **Repeats** set to 5 or more.

Click a verdict to see how it was computed.
Under each run name are the run conditions that differ from the Baseline (Model, Agent, Harness, Agent options, Config).
If one condition differs, its name shows. If two or more differ, their names follow `Differs · `.
Differs means the difference in results is hard to put down to one condition.
Match means every condition used for the verdict is the same. Not recorded means some condition was not recorded, so it is unknown whether they match.

- Up to 6 runs can be compared at once. With 6 selected, the other rows cannot be selected. Rows not selected still show values, but are marked **Not compared** and get no verdict.
- Runs whose repeats all failed or were stopped are left out of the table; the number left out shows next to the Summary title.
- Only finished repeats count. **Refresh** includes newly finished repeats.
- **Export** next to **Refresh** saves the Summary table of the compared runs, with their differences from the Baseline, in one Excel (.xlsx) file.
- **Edit runs** under ⋯ at the end of a row leaves some repeats of the run out.
- **Add group** under the table adds runs on the same taskset from another Experiment. Added runs are not copied into this Experiment.

| Bottom tab        | Shows                                                                                                                          |
| ----------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| By task           | Results per task. Select two trials of a task with split results and click **Compare traces** to see their Traces side by side |
| Stability         | The spread in success rate between repeats of the same run                                                                     |
| Model × Agent ref | Success rate per combination of model and agent version                                                                        |
| Conditions        | The run conditions compared with the Baseline. Rows with different values are colored                                          |

### Saving a report

**Save report** saves the current comparison (selected runs, left-out repeats, Baseline, task filter) with a title, question and Notes.
Reports open from **Saved reports** in the Experiment where they were saved.

- A report does not store results. Each time it opens, it recomputes from the stored runs. A group whose run was deleted shows as deleted.
- With a report open, **Save report** opens **Edit report**, where the Baseline can be changed. **Update report** overwrites the report with the current comparison.
- Changing the Taskset while a report is open closes the report.

## History

![History](images/history.png)

The History tab shows how one agent's score changed across commits.
It shows whether improvements add up, or whether a commit made things worse.

1. Choose Agent, Taskset and Model at the top. Only tasksets with runs of the agent are listed. Model shows only when two or more models were used on the chosen taskset. Opened with **History** in the agent details, the agent is already selected.
2. In the chart, **Runs** shows one dot per repeat, and **Commit avg** shows the average per commit and model. **Commit order** spaces commits evenly; **Date** places them by start time.
3. Hover over a dot to see its value. Under **Runs**, click a dot to open that repeat's results. With more than five models, lines are not drawn for the extra models.
4. In the Commits table under the chart, check the mean ± standard deviation and number of repeats per commit. Expand a row to list its repeats.

- Only finished repeats with at least one graded problem are shown. Fork runs are not included in commit averages.
- Repeats that ended after running only some of the selected tasks are included in the average. For a commit whose score dropped sharply, the graded count in its expanded row is worth checking as well.
- Agents that run without a repository record no commit, so they are not charted. They show as `(no commits)` in the Agent list.
