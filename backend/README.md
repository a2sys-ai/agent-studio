# backend

The API server: a FastAPI app (`studio.main:app`) with its settings, its database schema and the Alembic migrations.
It serves the API under `/api` and the API reference at `/docs`. In the server image it also serves the built web interface.

| Folder | What it holds |
|---|---|
| `src/studio/api/` | API routes |
| `src/studio/services/` | What the routes do: runs, results, comparison, sign-in and the rest |
| `src/studio/providers/` | Clients for outside systems: Kubernetes, GitHub, Google, model providers, result storage |
| `src/studio/fork/` | Fork engine that replays a trial from a chosen step. See [its README](src/studio/fork/README.md). |
| `src/studio/database/` | Tables and migrations |
| `src/studio/password_auth/` | Email and password sign-in, a module that can be removed. See [Sign-in](../docs/architecture/auth.md). |
| `src/studio/core/config.py` | Server settings. [Configuration](../docs/configuration.md) lists every one. |
| `tests/` | Unit tests, scenario tests against Postgres, and integration tests |

Run these from the repository root:

```sh
make dev-backend       # serve on port 8000 with reload
make test-backend      # unit tests, no database or cluster needed
make lint-backend      # ruff
make test-scenarios    # end-to-end API scenarios, needs TEST_DATABASE_URL
```

Without a `backend/.env` file the server starts with `ENV=local` on a new SQLite file and creates the schema itself.
The server does not migrate Postgres. Set `DATABASE_URL` and apply the migrations first:

```sh
cd backend && uv run alembic upgrade head
```

The migrations form one chain that starts from a baseline migration.
Every schema change needs a new migration whose parent is the current head, so the chain keeps a single head.
