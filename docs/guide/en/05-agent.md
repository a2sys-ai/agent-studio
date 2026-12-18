# Adding agents

An Experiment needs an agent before it can run.
An agent is a branch of a GitHub repository or a runtime built into Agent Studio. A commit or version is picked for each run.
An agent belongs to the Experiment it is added to, and it can be linked to other Experiments to be used there too.

1. Click **Add agent** at the top right of the Experiment.
2. Choose **New agent** to create one, or **Choose existing** to use an agent from another Experiment.
3. Fill in the fields or pick agents, then click **Add agent**.

## Adding a new agent

![Add agent](images/add-agent.png)

These are the fields of **New agent**.
They are checked while typing. If a field breaks a rule, the reason shows under it and **Add agent** is disabled.

| Field       | Content                                                                                                                                                                                                                                                                                  | Limits                                                                                                                                                    |
| ----------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Name        | The name that tells agents apart in the Experiment. Rules and duplicates are checked while typing                                                                                                                                                                                        | Required. Lowercase letters, digits and `-` only, up to 50 characters. Cannot start or end with `-`. Must be unique across all agents                     |
| Runtime     | How the agent is run. The runtime decides whether GitHub repo, Branch, Package Dir and Entry file appear. Defaults to terminus-2. The list has two groups: runtimes under Your repository run an agent from a GitHub repository, and runtimes under Built into Harbor need no repository | Required                                                                                                                                                  |
| GitHub repo | The repository that holds the agent code. Enter it as `owner/repo` to load its branches. Shown only for runtimes that need a repository                                                                                                                                                  | Required. A GitHub URL also works. If the repository cannot be read, "Repository not found. Check the name and access permissions." shows under the field |
| Branch      | The branch of the code to run. Pick it from the list after entering the repository. Shown only for runtimes that need a repository                                                                                                                                                       | Required. Cannot be changed after adding                                                                                                                  |
| Package Dir | The path of the agent package inside the repository. Leave it empty for the repository root. A change applies to runs submitted after it. Shown only for runtimes that need a repository                                                                                                 | Optional, up to 200 characters. Cannot start with `/` or have `..` as a folder                                                                            |
| Entry file  | The file to run, relative to Package Dir. Empty runs `main.py`; if the repository declares `[project.scripts]`, the declared script is used first. Shown only for runtimes that take an entry file                                                                                       | Optional, up to 200 characters                                                                                                                            |
| Labels      | Values shown in the agent details. Type one and press Enter                                                                                                                                                                                                                              | Optional. Up to 20, each up to 50 characters. The same value is added once                                                                                |
| Description | A description of the agent                                                                                                                                                                                                                                                               | Optional, up to 2000 characters                                                                                                                           |

- Agents with the same settings can be added under different names.
- An agent from another Experiment is picked in **Choose existing**. Adding the same agent again as a new one splits its runs between two agents, which then cannot be followed together in _GYM › Experiments › Comparing results › History_.

## Linking an existing agent

**Choose existing** lists the agents of every Experiment by name.
Search by name, creator, runtime, repository or branch.

1. Select the agents to link. Several can be selected.
2. Click **Add N agents**. The top of the Experiment shows how many agents were added and their names.

| Shown                     | Meaning                                                                        |
| ------------------------- | ------------------------------------------------------------------------------ |
| Used in N Experiments     | Not linked to this Experiment yet; the number of other Experiments that use it |
| Already registered        | Already linked to this Experiment, so it cannot be selected                    |
| **Archived**, **Restore** | The link was archived in this Experiment. **Restore** brings it back           |

- Agents that cannot be linked are listed with the reason.
- If another user links or deletes an agent while agents are being added, the list reloads and the changed rows update.
- A name or description changed in one Experiment also changes in every linked Experiment.

## Adding an ACP agent

The runtime **ACP agent** runs an agent that speaks the Agent Client Protocol (ACP). The agent's details, its runs and the API show this runtime as `acp`.
The repository is a uv Python project whose entry file starts the agent over standard input and output. The full format is in `docs/acp-agent-repo.md` of the Agent Studio source.
A run gives the agent the model as `AGENT_MODEL` and the user's key for it as `AGENT_API_KEY`. `AGENT_BASE_URL` is the key's address followed by `/v1`; a key at the official Anthropic address gets none, so these agents need a key at another address.

An agent that already has an ACP mode runs through a small repository whose `main.py` maps these variables and starts that mode. These two are in `harbor/agents/acp_repo_samples/` of the Agent Studio source; the folder is copied into the agent's repository.

| Agent            | Sample folder      | Description                                                                                                                                                                                                                |
| ---------------- | ------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| OpenHands CLI    | `openhands`        | Sets `LLM_API_KEY`, `LLM_BASE_URL` and `LLM_MODEL` (`openai/` followed by `AGENT_MODEL`), saves default agent settings if none exist, then runs `openhands acp --override-with-envs --always-approve`                      |
| DeepSeek harness | `deepseek-harness` | Sets `DEEPSEEK_API_KEY` and `DEEPSEEK_BASE_URL`, sets `DSH_PERMISSION_MODE=danger-full-access` so its shell commands run in the task container, which has no sandbox for them, then starts the bundled `dsh --profile acp` |

- The DeepSeek harness calls the Anthropic Messages API at `AGENT_BASE_URL/messages`, so it needs a key whose address serves that API. Registering the key also checks that the address lists models at `/v1/models`.
- Neither agent reports token usage over ACP, so tokens and cost stay empty for their runs.

## Finding an agent

When the Agents table on the Overview tab has more than 10 agents, a search box and sorting appear.
Type part of a name, creator, repository or branch to keep only the matching agents; case does not matter.
Sort by registration order, name or most repeats.

## Agent details

Click an agent name in the Agents table to open its details.

| Area                | Shows                                                                                                                                      |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| Description         | The description entered when the agent was added                                                                                           |
| Runs                | The latest 5 repeats of this agent in this Experiment. Click a row to open _GYM › Experiments › Analyzing results_                         |
| **Version History** | For runtimes that need a repository, the list of commits. Other runtimes set the version when a run is submitted                           |
| Meta                | Runtime, repository, branch, package_dir, entry_file, creator, registration date                                                           |
| Experiments         | The Experiments that use this agent, their run counts and whether the link is archived. Click a name to open this agent in that Experiment |

- **History**: opens the History tab with this agent selected. See _GYM › Experiments › Comparing results › History_.
- **Add runs**: opens _GYM › Experiments › Running_ with this agent selected.
- **Edit**: edits the agent. See _GYM › Experiments › Adding agents › Editing an agent_.
- **Remove**: removes the agent from this Experiment or archives it. See _GYM › Experiments › Adding agents › Removing an agent_.

## Editing an agent

Click **Edit** in the agent details to change Name, Package Dir, Entry File, Labels and Description.
The limits are the same as in _GYM › Experiments › Adding agents › Adding a new agent_.

- The repository and branch show as **Locked** and cannot be changed. Changing them requires a new agent.
- If the agent is linked to other Experiments, their names show at the top, and saved changes apply there too.
- An archived agent cannot be edited.

## Removing an agent

**Remove** in the agent details only affects the link to this Experiment. What happens depends on whether the agent has runs in this Experiment.

| Case     | Result                                                                                                                                                                                                                                                                 |
| -------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| No runs  | Click **Remove** in the dialog to remove it from this Experiment. If no other Experiment links it, the agent is deleted and its name can be used again                                                                                                                 |
| Has runs | The link is archived instead, and the dialog button reads **Archive**. Run records are kept, and the agent stays in the Agents table as **Archived**. New runs with it cannot be added in this Experiment; other Experiments keep using it. **Restore** brings it back |

To delete the run records as well, click **Delete with runs** in the Archive dialog, then **Delete N runs**.
For an agent that is already archived, **Remove** opens this delete dialog directly.
The run records in this Experiment are deleted, and this cannot be undone.
Run records in other Experiments and output files in storage are kept.
If any run has not finished when **Delete N runs** is clicked, the dialog shows "Some runs have not finished. Stop the runs first." and nothing is deleted.
