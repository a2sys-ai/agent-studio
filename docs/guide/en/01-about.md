# About

Agent Studio is a self-hosted tool for evaluating and improving AI agents on benchmarks. Trusting a single change to an agent can take hundreds of trials and thousands of recorded steps; Agent Studio is built to bear the load and, over time, to hand more of it to the agents themselves.
Agent Studio is the foundation of a larger loop that starts in an agent's Traces and reaches down to the infrastructure it runs on, aimed at agents that finish more tasks, faster and for less. The current open-source version, v0.1.1, covers the first part of the loop:
 
- An environment to run agents on benchmarks and compare the results
- Analysis of each agent action through Trace data, to find specific points to improve
- Continuing an agent from a chosen step of its workflow, to experiment and compare the results
 
The open-source edition is installed and run by the people who use it, on their own machine or cluster.
 
```cycle
Edit and commit the agent
Evaluate the commit in Studio
Trace where it failed
Fork from the failing step to verify a fix
```

## Why Agent Studio?

Improving an agent is iterative work, and Agent Studio is built to make experiments cheap to set up and easy to trust. A single Experiment holds a whole matrix of agents, commits, models and tasksets, any trial can be replayed up to a chosen step and branched from there, and every model call and tool call is kept in its Trace.
With the current version, v0.1.1, users can:
 
- Run an agent from a commit in a GitHub repository. Each result is recorded with the commit and the model.
- Compare two results on the same taskset down to the run details, and tell whether they really differ or only vary from repeat to repeat (Better, Worse, Uncertain).
- Find why an agent failed in its Trace, which records every model call and tool call step by step.
- Change only one condition at the suspected step and run again from there (Fork) to verify the cause.
 
Every turn of the loop starts with building the agent and ends with knowing exactly what to build next.
 
_Getting started_ walks through the first run, and _GYM › Experiments › Adding agents_ shows how to add an agent from a GitHub repository.
 
> Later releases go deeper into trace analysis, agent run management and more, and each one closes more of the loop.

## Features

| Menu      | Feature                    | Description                                                                        |
| --------- | -------------------------- | ---------------------------------------------------------------------------------- |
| GYM       | _GYM › Experiments_        | Adds agents, runs them, analyzes and compares results, and checks causes with Fork |
| GYM       | _GYM › Datasets_           | Browses the datasets used for evaluation and builds tasksets                       |
| User menu | _Settings › User Settings_ | Manages the API keys for model calls, the API tokens and the password              |
| User menu | _Settings › Users_         | Adds users and manages their roles [Admin]                                         |

## Terms

| Term       | Definition                                                                                                                                                          |
| ---------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Experiment | A unit of work for one evaluation goal. Agents are added, run and compared inside an Experiment                                                                     |
| Agent      | What is evaluated. Usually code on a branch of a GitHub repository; an agent built into Agent Studio can also be picked. A commit or version is chosen for each run. |
| Runtime    | How the agent is run. The fields to fill in when adding and running an agent depend on the runtime                                                                  |
| Task       | One benchmark problem. Also mentioned as a problem                                                                                                               |
| Dataset    | A versioned customized collection of tasks                                                                                                                                     |
| Taskset    | A named set of tasks. Its content is fixed after its first run, so every later run uses the same problems                                                           |
| Run        | A run condition: an agent version and a model. Each execution of a run is a repeat                                                                                  |
| Trial      | The record of running one task once. The Trace and output files are kept per trial                                                                                  |
| Trace      | The record of the model calls and tool calls the agent made in a trial                                                                                              |
| Fork       | Continuing a trial from a chosen step of its Trace, with changed conditions                                                                                         |
