# Getting started

## Sign-in and API-Keys

[![Video: Sign-in and API keys](images/video-sign-in-api-keys.png)](https://www.youtube.com/watch?v=mnO2LuFq9F8)

- Agent Studio supports account registration and sign-in by email, Google or GitHub, depending on the installation.
- API Keys supports both built-in and custom providers.
- Verify and save checks the key with the provider before saving it.

## Create a Taskset

[![Video: Create a Taskset](images/video-create-taskset.png)](https://www.youtube.com/watch?v=-GWBkOnYVr4)

- The Datasets page supports searches for datasets and individual tasks.
- A taskset groups selected tasks for reuse across runs.
- Admins can review the selected tasks before publishing a taskset.

## Experiments and Agents

[![Video: Experiments and Agents](images/video-experiments-and-agents.png)](https://www.youtube.com/watch?v=rFOreo8x28c)

- An experiment keeps related agents, runs and results together.
- New agents can use a built-in runtime or code from a GitHub repository.
- An existing agent can belong to multiple experiments that share its name and description.

## First Benchmark Run

[![Video: First Benchmark Run](images/video-first-benchmark-run.png)](https://www.youtube.com/watch?v=TdLlGjTnohM)

- Each run pairs an agent version and model with a taskset.
- Run settings control repeats, concurrent trials, timeouts and tags.
- The run page shows progress, the overall score and the reward for each task.

## Duplicate and Change Model

[![Video: Duplicate and Change Model](images/video-duplicate-and-change-model.png)](https://www.youtube.com/watch?v=_7yL2xyxr9M)

- Duplicate copies the run settings and preserves the original results.
- The copy can use a different model with the same provider, agent version and taskset.
- The two scores show how the models performed under the same conditions.

## Repeat and Inspect Variation

[![Video: Repeat and Inspect Variation](images/video-repeat-and-inspect-variation.png)](https://www.youtube.com/watch?v=5hbc-oJghoI)

- Add repeat runs the same tasks again with the same agent and model.
- The results show the success rate for each repeat and the overall success rate.
- The Flaky filter identifies tasks that passed in some repeats and failed in others.

## Compare Models

[![Video: Compare Models](images/video-compare-models.png)](https://www.youtube.com/watch?v=ZS9bnej4y9c)

- Summary compares success rates, repeat counts and average cost per task across models.
- Conditions highlights settings that differ between runs.
- By task shows how often each model succeeded on each task.

## Diagnose with Trace and Files

[![Video: Diagnose with Trace and Files](images/video-diagnose-with-trace-and-files.png)](https://www.youtube.com/watch?v=mBIMXcQ-H5g)

- The trial overview shows the reward and the number of tests that passed.
- Trace shows the sequence of model calls, tool inputs and outputs.
- Verifier logs in Files show where actual results differed from expected results.

## Fork and Compare

[![Video: Fork and Compare](images/video-fork-and-compare.png)](https://www.youtube.com/watch?v=7r1J42NLrZ0)

- Fork here creates a branch at a selected step and preserves the original trial.
- Add message adds an instruction for the agent to follow from the branch point.
- Side by side shows how the original and fork differ in actions, outcomes and rewards.