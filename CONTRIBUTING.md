# Contributing to Agent Studio

Thank you for considering a contribution to Agent Studio.

Contributions are welcome in these forms:

- Bug reports and feature requests in [Issues](https://github.com/a2sys-ai/agent-studio/issues/new/choose).
- Comments on existing issues with details, reproductions or use cases.
- Pull requests.

This guide covers how a pull request lands, how commits are signed off, and the conventions the project follows.

> [!NOTE]
> v0.1.0 is the first release of the open source edition, and other parts of Agent Studio are still being brought into it.
> While the project is at this early stage, responses to issues and pull requests may be slow.

## Making a change

Maintainers apply an accepted pull request upstream, and the change ships in the next release.
The original pull request is then closed, so it shows as "closed" rather than "merged".

A pull request is expected to meet these conditions:

1. It follows a search of the existing issues. A larger change starts with an issue that agrees on the approach before any code is written.
2. It comes from a branch of a fork, created from `main`.
3. It holds one change.
4. It adds or updates tests alongside any behavior change.
5. It fills in the pull request template and mentions the issue it addresses.
6. Every commit in it is signed off, as described in [Developer Certificate of Origin](#developer-certificate-of-origin-dco).

## Repository structure

| Folder | Content |
|---|---|
| [`backend/`](backend/README.md) | API server and database schema |
| [`deploy/`](deploy/README.md) | Installs the server and its database: [Docker Compose](deploy/compose/README.md) on one machine, [Helm chart](deploy/helm/agent-studio/README.md) on Kubernetes |
| [`frontend/`](frontend/README.md) | Web interface |
| [`harbor/`](harbor/README.md) | Runner image that runs an agent on benchmark tasks |
| [`backend/src/studio/fork/`](backend/src/studio/fork/README.md) | Fork engine, which the server and the runner both use |

[Architecture overview](docs/architecture/overview.md) shows how these parts connect and what happens during one Run.

## Development setup

Prerequisites:

- Git.
- [uv](https://docs.astral.sh/uv/) and Python 3.12. The backend is pinned to and tested on Python 3.12 only; uv downloads it when it is not installed.
- Node.js 24 and npm.
- GNU Make.

These commands install the dependencies and start the backend and the frontend:

```sh
make install
make dev
```

The web interface is then at http://localhost:5173.
The frontend dev server sends `/api` to the backend on port 8000.
By default the backend runs with `ENV=local` on a new SQLite file that is deleted when it stops, and a visitor who has not signed in can only view.
Signing in as an admin takes a `backend/.env`, copied from [`backend/.env.example`](backend/.env.example), with `INITIAL_ADMIN_EMAIL` and `INITIAL_ADMIN_PASSWORD` added. The example file does not list them.
[Configuration](docs/configuration.md) lists every setting.

## API reference

While `make dev` runs, the API reference is at http://localhost:8000/docs and the OpenAPI document at `/openapi.json`.

## Run the sample experiment

`make dev` has no cluster and none of the [Run settings](docs/configuration.md#runs), so it cannot start a Run.
Following a Run to its result and Trace takes the Docker Compose install with [Runs](deploy/compose/README.md#runs) turned on, as in [Try a sample run](deploy/compose/README.md#try-a-sample-run). If Compose keeps its default port 8000, `make dev` has to be stopped first.
Compose builds the server and runner images from the working copy, so after a code change, a rebuild as in [Upgrade](deploy/compose/README.md#upgrade) makes the next Run use the change.
[How a Run goes](docs/architecture/overview.md#how-a-run-goes) follows a Run through the code.

## Database migrations

A change to a table in `backend/src/studio/database/tables/` or `backend/src/studio/password_auth/tables.py` needs a migration in `backend/src/studio/database/migrations/versions/` in the same pull request.
`make dev` and `make test-backend` build their SQLite schema straight from the tables, so a missing migration does not show up locally.
The migration takes the ID after the one `uv run alembic heads` prints, such as `0009` after `0008`, so the chain keeps a single head.
Autogenerate compares the tables with a database at the current head, so `DATABASE_URL` must point to a PostgreSQL that can be thrown away, never a shared one, with the `postgresql+asyncpg://` scheme. These commands run in `backend/`:

```sh
uv run alembic heads
uv run alembic upgrade head
# Replace 0009 with the ID after the head printed above.
uv run alembic revision --autogenerate --rev-id 0009 -m "add user nickname"
uv run ruff format .
```

Before formatting, the generated file needs a read-through to fix what autogenerate cannot know, such as data that has to move.
The `backend-integration` check on each pull request runs every migration up and down on PostgreSQL and checks that they match the tables.

## Make targets

`make help` lists every target.
The most used ones:

| Task | Target | Description |
|---|---|---|
| Setup | `make install` | Installs the backend and frontend dependencies. |
| Setup | `make install-backend-ci`, `make install-frontend-ci` | Installs them exactly as the lock files say, as CI does. |
| Lint | `make lint` | Runs `lint-backend` (ruff) and `lint-frontend` (ESLint, locale keys and Prettier). |
| Lint | `make lint-harbor` | Lints `harbor/` with the backend ruff rules. |
| Test | `make test` | Runs `test-backend` and `test-frontend`, which need no database or cluster. |
| Test | `make test-backend ARGS=...` | Runs the backend tests, passing `ARGS` to pytest, such as `ARGS="-k config"`. |
| Test | `make test-scenarios` | Runs the end-to-end backend scenarios against the Postgres server in `TEST_DATABASE_URL`. |
| Test | `make test-integration` | Runs the backend integration tests against Postgres and Kubernetes, skipping what they cannot reach. With `TEST_DATABASE_URL` set, an unreachable Postgres fails the run instead. |
| Test | `make test-harbor`, `make test-fork` | Runs the runner tests and the fork engine tests. |
| Run locally | `make dev` | Runs the backend (port 8000) and the frontend (port 5173), reloading on changes. |
| Run locally | `make dev-backend`, `make dev-frontend` | Runs one of the two. |
| Build | `make build` | Builds the frontend for production. |
| Licenses | `make licenses` | Regenerates [third-party licenses](docs/third-party-licenses.md) and fails if a license needs review. Run it after any lock file change. |

`make lint` and `make test` must pass before a pull request is opened.

## Commit messages

- Commit messages, code comments and documentation are written in English.
- Every commit is signed off (`git commit -s`).

### Commit message format

- The subject starts with a type such as `feat:`, `fix:`, `docs:` or `chore:`, followed by a short summary.

## Code comments

Most code needs no comment.
A comment belongs only where the reason behind the code is not clear from the code itself, and it is kept to a line or two.
If a clearer name would make the comment unnecessary, renaming is preferred.

These stay out of comments, because they belong in the commit message or the pull request description:

- A restatement of what the code does.
- The history of how the code reached its current form.
- Issue or pull request numbers.
- Notes on work in progress.

Public API is the exception and always gets a doc comment: backend API routes, settings, and public functions and types.
When a change alters the behavior a doc comment describes, the same change updates the doc comment.

Before a comment or an error message states how an external system behaves, such as Harbor, GitHub or a model provider's API, the claim is checked against that system's official documentation.

Comments and docstrings are written in English.
Some code moved over from the internal edition still carries Korean comments, which are being cleaned up and translated.

## Interface text and locale keys

The web interface reads its text from locale files, one file per area and language: `frontend/src/locales/<language>/<area>.json`.
English (`en`) is the source language and Korean (`ko`) is the translation.
Components read text with `useTranslation` from `react-i18next`, as in `t('runs.list.empty')`.

Keys follow these rules:

| Rule | Example | Why |
|---|---|---|
| A key has three parts: `<area>.<screen>.<element>`. | `runs.list.empty` | Every key reads the same way, so the key alone tells where the text is shown. |
| The area is the name of the locale file. Inside the file, the screen is nested and then the element. | `runs.list.empty` is `{ "list": { "empty": "..." } }` in `runs.json` | The first part of a key tells which file holds it. |
| The area is the folder under `frontend/src/routes` that the screen lives in, such as `runs` or `experiments`. Text outside a route folder (layouts, shared components, sign-in) and text used by more than one area goes in `common`. | `experiments.agentPage.title`, `common.languageMenu.label` | Each file follows a folder that already exists, and shared words such as Cancel and Save have one home. |
| The screen is the page or component, and the element is the piece of text, both in camelCase. | `runs.detail.cancelButton` | Keys look the same in every file. |
| A key is named by what the text is for, never by the text itself. | `runs.list.empty`, not `runs.list.noRunsYet` | Rewording the English must not change the key, or the Korean translation loses its link. |
| A sentence stays in one key, with values passed in. Counts use the i18next plural suffixes `_one` and `_other`. | `runs.list.count_one`: `"{{count}} run"`, `runs.list.count_other`: `"{{count}} runs"` | Word order differs between languages, so sentences glued together from pieces cannot be translated. Korean uses only `_other`, but `ko` keeps a `_one` key too so both files have the same keys. |
| Every language has the same keys. A new key goes into `en` and `ko` in the same change. | | `make lint-frontend` fails when a language has a key the others lack. |

Screen tests run in Korean whatever the default language is, so a test can keep finding elements by their Korean text.

## Security issues

Security vulnerabilities must not be reported in a public issue or pull request.
The private reporting process is described in [SECURITY.md](SECURITY.md).

## Code of Conduct

Everyone who takes part in the project, including in issues and discussions, is expected to follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## License

Agent Studio is licensed under the [Apache License 2.0](LICENSE).
The project does not use a Contributor License Agreement (CLA).
Under section 5 of the Apache License 2.0, any contribution intentionally submitted for inclusion in the project is licensed under the same license, unless the contributor explicitly states otherwise.

### Developer Certificate of Origin (DCO)

Every commit must carry a `Signed-off-by` line with the author's real name and an email address where they can be reached:

```
Signed-off-by: Full Name <name@example.com>
```

Git adds the line when a commit is made with `-s`:

```sh
git commit -s -m "docs: describe the change"
```

A sign-off certifies the [Developer Certificate of Origin 1.1](https://developercertificate.org/): the author wrote the change, or otherwise has the right to submit it under the project's license.
The sign-off, including the name and email address in it, becomes part of the project's public record.

A check that verifies the sign-off on every pull request will be added.
Until then, maintainers check it during review.

### Fixing a missing sign-off

A missing sign-off on the last commit is added by amending the commit:

```sh
git commit --amend -s --no-edit
```

To sign off every commit on a branch, rebase the branch onto `main` of the main repository.
Here `upstream` is the remote that points to the main repository, not to a fork.
This applies the author's sign-off to every rebased commit, so it is only for commits the author can certify.

```sh
git fetch upstream main
git rebase --signoff upstream/main
git push --force-with-lease
```
