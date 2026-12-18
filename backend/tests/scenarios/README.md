# Smoke scenarios

Each `test_*.py` walks through one area of the product end to end through the API.
These are smoke tests, not a replacement for unit tests, browser checks or installation verification.
The application factory, lifespan, authentication, authorization, services, SQL transactions and response models are real.
OAuth and provider HTTP, object storage and runner submission, status and stop are test boundaries.
Real HTTP calls fail the test, so no provider credentials, cluster or cloud account is used.

| File | Flow |
| --- | --- |
| `test_identity.py` | Google and GitHub sign-in, domain rejection, role update, personal token use, expiry and revocation, personal provider key create, read, update and delete |
| `test_run_lifecycle.py` | Publish and select a Dataset, create, lock and copy a Task set, create an Experiment and a built-in Agent, submit, query, list and stop a Run |
| `test_trace.py` | Completed Run fixture, model and tool spans, timing, tokens and cost, artifact read, ZIP download, .xlsx export of Problems × repeats and Repeats by session and by personal token |
| `test_fork.py` | Register a trial through the Run API, inspect a rollout and a step, submit a Fork once per idempotency key, inspect lineage |
| `test_compare.py` | Two completed Run fixtures, real result aggregation, task comparison and conditions, .xlsx export of the Summary table by session and by personal token, saved report round trip and its export |
| `test_local_login.py` | Start without Google, initial admin, add a user, sign in and out, change and reset a password |

Completed Run data and artifacts are synthetic fixtures.
Submitting and stopping a Run does not run or grade an agent.
Fork runs the real rollout API and spec validation with a recording executor.
Running a sandbox, replaying sessions and checking scores belong to installation verification.

## Run

`TEST_DATABASE_URL` names a Postgres server the suite can connect to, and the user must be allowed to run `CREATE DATABASE`.
The suite creates its own database on that server for the session, migrates it to head, empties it between tests and drops it at the end.
Tables in the database named by the URL are never read, emptied or migrated.
The URL must use `postgresql+asyncpg`.

```sh
docker run --name studio-scenarios -d -p 127.0.0.1:55484:5432 \
  -e POSTGRES_USER=studio -e POSTGRES_PASSWORD=studio \
  -e POSTGRES_DB=studio_scenarios postgres:17
export TEST_DATABASE_URL=postgresql+asyncpg://studio:studio@localhost:55484/studio_scenarios
make install-backend-ci
make test-scenarios
docker rm -f studio-scenarios
```

Wait for `docker exec studio-scenarios pg_isready -U studio` to succeed before you run the target.
A missing URL, an unavailable database, a migration or import error, or an unexpected real HTTP call fails the suite instead of skipping it.
CI starts its own Postgres service and applies the migrations in a separate step before it runs the same Make target.

To run one file, use `ARGS='-k test_trace'`; the target already selects this folder.
`make test-backend` leaves out the `scenario` marker, so unit tests never need Postgres.

## Local sign-in routes

`test_local_login.py` uses these routes.

| Operation | Route |
| --- | --- |
| Initial admin | `INITIAL_ADMIN_EMAIL`, `INITIAL_ADMIN_PASSWORD` |
| Sign in | `POST /api/auth/password/login` with `email`, `password` |
| Add a user | `POST /api/users` with `email`, `name`, `password`, optional `role` (default `member`), admin only |
| Change your password | `POST /api/auth/password` with `current_password`, `new_password`; the scenario checks only that a wrong current password gets a 422. `tests/unit/password_auth/test_manage.py` checks the error field (`test_a_wrong_current_password_is_a_422_on_that_field`) and the lock after repeated wrong passwords, a 429 with `Retry-After` (`test_wrong_current_passwords_lock_the_account_for_15_minutes`) |
| Reset a user's password | `POST /api/users/{email}/password` with `password`, admin only, not for yourself |
| Current user and sign-out | `/api/auth/me` and `/api/auth/logout` |
