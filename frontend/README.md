# frontend

The web interface: a React and TypeScript app built with Vite.
It covers sign-in, Experiments, Agents, Runs and their results, Trace, Fork, Compare, Datasets, User Settings, Users and the User Guide.

| Folder            | What it holds                                                           |
| ----------------- | ----------------------------------------------------------------------- |
| `src/routes/`     | Screens, one folder per area                                            |
| `src/app/`        | Router and the list of screens                                          |
| `src/layouts/`    | Top bar, side menu and user menu                                        |
| `src/components/` | Shared components                                                       |
| `src/api/`        | API calls and queries                                                   |
| `src/auth/`       | Sign-in methods. `src/auth/password/` is the email and password module. |
| `src/locales/`    | Interface text, one file per area and language                          |

Run these from the repository root:

```sh
make dev-frontend    # dev server on http://localhost:5173
make test-frontend   # Vitest
make lint-frontend   # ESLint, locale keys and Prettier
make build           # production build in frontend/dist
```

The dev server sends `/api` and `/healthz` to the backend on port 8000, so the backend must be running too, from `make dev` or `make dev-backend`.
The user guide pages come from [`docs/guide`](../docs/guide/), one folder per interface language.
[CONTRIBUTING.md](../CONTRIBUTING.md#interface-text-and-locale-keys) explains how to name locale keys.
