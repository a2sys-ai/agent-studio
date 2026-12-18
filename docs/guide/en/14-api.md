# Calling the API

Most of what is done on screen can also be done through the API.
The screens authenticate with the session cookie set at sign-in. Scripts cannot get that cookie, so they send a token in the `Authorization` header.
There are two kinds of token: a user API token and the admin token.

The examples below set the Studio address once in `STUDIO_URL`; its value is replaced with the address of the installation.

```
export STUDIO_URL=http://localhost:8000
```

## Calling with a user API token

1. Create a token in _Settings › User Settings › Studio API Tokens_ and copy its value. The value is shown only once, right after it is created.
2. Put the token in the request header. The request is handled with the role and permissions of the user who created the token.

```
curl -H "Authorization: Bearer $MY_TOKEN" \
     "$STUDIO_URL/api/runs"
```

- Requests with an expired or deleted token return 401.
- A token whose value was lost should be deleted with **Revoke** in _Settings › User Settings › Studio API Tokens_ and replaced with a new one.

## Calling with the admin token [Admin]

The admin token is a single token in the deployment settings. Its value cannot be seen on screen.
Requests are handled with admin permissions, and the account in `X-User-Email` is recorded as the user who created the run or resource.

```
curl -H "Authorization: Bearer $TOKEN" \
     -H "X-User-Email: user@example.com" \
     "$STUDIO_URL/api/runs"
```

| Header        | Value                                                                                                    |
| ------------- | -------------------------------------------------------------------------------------------------------- |
| Authorization | `Bearer` followed by the admin token from the deployment settings. It must match exactly                 |
| X-User-Email  | Recorded as the requesting user. It must be an existing account; the header does not create new accounts |

- A wrong token and an unregistered email both return 401, and the response does not say which.
- If the server has no admin token set, even a correct value returns 401.

## What tokens cannot do

These requests return 403 with any token and are done on screen instead:

- `DELETE` requests (deleting runs or agents)
- Changing user information (such as roles)
- Changing the owner
- Creating a new API token
- Changing passwords, adding user accounts and resetting passwords

> A token can replace a provider API key with `PUT /api/me/api-keys/{provider}`. The new key is checked with the provider before saving. If it is rejected, the request returns 422 and the current key stays. The old key is not kept, so this cannot be undone.

The endpoint list is at [/docs](/docs).
Enter both headers in **Authorize** on the `/docs` page to try requests in the browser.

## Key fields of the run submission API

### Grading model

- For datasets whose grading calls a model, such as ReviewBench, leaving out `verifier_model` grades with the model set in Agent Studio. Another model is chosen with an id from `GET /api/studio-models`. The grading model used is kept in `verifier_model` of `GET /api/runs/{id}`. Sending `verifier_model` for a dataset that does not grade with a model is rejected with 422. If the installation has no grading model or grading key set, submissions for datasets that grade with a model are rejected with 503; the operator has to set them.

### Score fields in responses

| Field                                      | Meaning                                                                                                                                     |
| ------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------- |
| resolved                                   | The number passed                                                                                                                           |
| scoring.metric                             | How the run score is computed. `accuracy` is the share of trials passed, `mean` the average reward. Datasets with no setting use `accuracy` |
| `scoring.reward_min`, `scoring.reward_max` | The reward range                                                                                                                            |
| scoring.pass_threshold                     | The threshold to count as passed. Datasets with `null` (AlgoTune) have no passes, so `resolved` is always 0                                 |
| `scoring.bar_max`, `scoring.unit`          | The value that fills the bar, and the display unit                                                                                          |
| scoring_method                             | One line describing the dataset's grading. Only on datasets that record it                                                                  |
| mean_scored                                | `true` for runs whose `scoring.metric` is `mean` (ReviewBench, AlgoTune, SLDBench, AutomationBench and so on)                               |
| reward_sum                                 | The numerator of the score for `mean_scored` runs: the sum of rewards per task. `null` for other runs                                       |

Each item of `GET /api/datasets` returns the same `scoring` and `scoring_method`.

### Run options

- `agent_options` of `POST /api/runs` are the run options passed to the runtime. The accepted names, types, choices and supported versions are listed in `options` of `GET /api/runtimes`. Options or values the chosen `agent_version` does not accept are rejected with 422.
- Option values are kept in run records, so secrets must not be put in them.
- When several agents are sent with `POST /api/runs/batch`, `agent_options`, `harness_selection` and `agent_log_level` go in each item of `agents`. Putting them outside is rejected with 422.
- `POST /api/runtimes/{name}/option-drops` tells which options LiteLLM drops from calls for the chosen model. It is a warning only and does not block submission.

## Requesting a fork

Everything **Fork here** does on screen can also be done through the API.
For what can be changed and when a fork is not possible, see _GYM › Experiments › Fork_.

| Order | Request                                               | Description                                                                                        |
| ----- | ----------------------------------------------------- | -------------------------------------------------------------------------------------------------- |
| 1     | POST /api/runs/{id}/rollout?trial=\<trial>            | Gets the trial's rollout. The first call registers it                                              |
| 2     | GET /api/rollouts/{rollout_id}/steps/{part}/{step_id} | Reads the tool calls and results of the step to branch from                                        |
| 3     | POST /api/rollouts/{rollout_id}/forks                 | Submits the fork. It creates a new rollout and a run with one problem                              |
| 4     | GET /api/rollouts/{rollout_id}                        | With the `id` from the response of step 3 as `rollout_id`, checks the fork's `status` and `reward` |

- `trial` takes the `trial_name` returned by `GET /api/runs/{id}/results`.
- The `rollout_id` in steps 2 and 3 is the `id` of the original rollout from step 1. The `rollout_id` in step 4 is the `id` of the fork from step 3. Calling step 4 with the original rollout id returns the original trial's status and score without an error, so the two must not be mixed.
- Step 1 must be called with `POST`. A `GET` on the same path only finds rollouts already registered, so it returns 404 for a trial that was never forked.
- A step's `part` and `step_id` are in `GET /api/runs/{id}/trace?trial=<trial>`, on nodes whose `step` is filled in. A node with an empty `step` cannot be a branch point.

The body of step 3 follows `ForkRequest` in the endpoint list (`/docs`).
`ROLLOUT_ID` holds the `id` of the original rollout from step 1.
The `Idempotency-Key` is made once per submission and kept in a variable, and its printed value is noted for retries. If the value is empty, the shell does not send the request.

```
IDEMPOTENCY_KEY=$(uuidgen)
echo "$IDEMPOTENCY_KEY"

curl -X POST \
     -H "Authorization: Bearer $TOKEN" \
     -H "X-User-Email: user@example.com" \
     -H "Idempotency-Key: ${IDEMPOTENCY_KEY:?}" \
     -H "Content-Type: application/json" \
     -d '{"forked_from": {"part": 0, "step_id": 12},
          "edits": [{"type": "append_user_message",
                     "content": "Before editing, read the failing test output and find the cause"}]}' \
     "$STUDIO_URL/api/rollouts/$ROLLOUT_ID/forks"
```

| Field       | Value                                                                                                                                                                                                                                                                                                                   |
| ----------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| forked_from | The `part` and `step_id` of the last step to keep                                                                                                                                                                                                                                                                       |
| edits       | Choose from `append_user_message`, `edit_tool_result` and `edit_tool_call`. Empty continues unchanged.           Only one `append_user_message` is allowed, `edit_tool_call` and `edit_tool_result` cannot go together, and the same `tool_call_id` cannot be edited twice. A violation returns 422 `invalid_fork_spec` |
| overrides   | `{"model": "..."}` changes the model and `{"agent": {"kind": "...", "ref": "..."}}` changes the harness version. `kind` is one of `commit`, `package` and `runner_image`. If the harness does not accept the given version, the fork ends as `failed`. Left out, the original model and version are used                |
| replay      | `{"strict": true}` stops when the replay result differs from the record. Defaults to `false`. Sending `true` for a harness that cannot compare results with the record, such as terminus-2, returns 422 `strict_unsupported`                                                                                            |

- Each submission needs a new `Idempotency-Key`. A retry after no response came back must send the first submission's key, account (token and `X-User-Email`), `ROLLOUT_ID` and body unchanged: only the curl command runs again, not the `IDEMPOTENCY_KEY=$(uuidgen)` line. If another fork was submitted since then, or the shell is new, `IDEMPOTENCY_KEY` has to be set back to the value noted first. If a fork already exists for this key, the response is 200 with that rollout, and no new run starts. If not, it is handled like a first submission and returns 201 when it creates the fork. In the rare case where the server started the run but failed to save the fork, there is no fork for the key, so the run can execute twice. Keys are kept per account, so sending from another account creates a new fork.
- Sending again without a key runs the same fork once more as another run. Sending a different body with the same key returns 422.
- A fork's `status` starts at `queued` and ends at `completed` or `failed`; it may skip `running`. Waiting for the end means checking until it is `completed` or `failed`.
- It can take up to about 2 minutes after a fork ends for its status to update, so checking about once a minute is enough.
- From the response of step 3 on, the fork run's id is in `studio.run` of `labels`.
- `reward` may be empty even when `completed`. That happens when the grading result file could not be read.
- A fork that ended as `failed` has its reason in `failure`. If the fork ended because its record could not be read, `failure` may be empty.
