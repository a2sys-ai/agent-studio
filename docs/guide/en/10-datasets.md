# Datasets

Datasets lists the benchmark datasets and their tasks, and builds tasksets from chosen tasks.
Published tasksets can be chosen in _GYM › Experiments › Running_. After its first run, a taskset's name and tasks are fixed.

> The list shows the datasets of the public Harbor registry and Harbor Hub, along with any from a dataset repository set at installation. To run a dataset's tasks, an Admin builds a taskset from them.

![Datasets](images/datasets.png)

## Datasets list

Admins manage every dataset in the registry, and whether it is published, in **All registry (N)**.

## Dataset details

![Dataset details](images/dataset.png)

| Tab              | Content                                                                     |
| ---------------- | --------------------------------------------------------------------------- |
| **About**        | Description, recommended use, version, source                               |
| **Tasks (N)**    | The task list. Click a task to see its instructions and results per task    |
| **Tasksets (N)** | Number of tasks, status, number of runs and Experiments in use, per taskset |
| **Usage**        | Experiments and runs that used the dataset                                  |
| **Manage**       | Publishing settings (Admin)                                                 |

The buttons at the top depend on the role. Admins see **Publish** (or **Unpublish**), **Edit details** and **New taskset**. Other users see **Use in New Experiment**, which lists the dataset's published tasksets; choosing one opens **New Experiment** with that taskset filled in. It is disabled while the dataset has no published taskset.

## Creating a taskset (Admin)

In **New taskset**, enter a name and description, pick tasks in **All tasks** and save.
**Select all N** selects every task found by the search, beyond the 100 rows shown.

| Field           | Content                                                                                                        | Limits                                                                                                   |
| --------------- | -------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------- |
| **Name**        | The taskset name. Shown in the Taskset list when running and in comparisons                                    | Required. Letters, digits, `_`, `.` and `-` only, up to 200 characters. Cannot change once used in a run |
| **Description** | How the taskset was built or what it is for                                                                    | Optional, up to 2000 characters                                                                          |
| Tasks           | The tasks to include, picked in **All tasks**. A search narrows them, and **Select all N** selects every match | At least one. Cannot change once used in a run                                                           |

## Managing tasksets (Admin)

- A taskset not yet used in a run can have its name, description and tasks changed. A taskset used in a run can only have its description and publishing changed.
- Changing the tasks requires copying the taskset with **Duplicate** and editing the copy.
- **Published** hides a taskset, and **Hidden** publishes it. Hidden tasksets do not show when running. For Admins, though, **Add runs** still shows a hidden taskset if the Experiment used it last or it was opened with **Duplicate** on a run.
- An archived taskset can be published after it is unarchived.

## Publishing a dataset (Admin)

Publishing is set on the **Manage** tab.

| Field                | Content                                                                                                                                                                       |
| -------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Publish**          | Whether it is published. Published datasets show to every user                                                                                                                |
| **Details**          | Display title, description, recommended use. With an empty title, the registry name shows                                                                                     |
| **Version & source** | Source, published version, latest version, network settings. **Select version** changes the published version, and **Refresh from registry** reloads the registry information |
