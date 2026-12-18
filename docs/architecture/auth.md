# Sign-in

Agent Studio signs people in three ways. Each is on when the server has its settings.

| Method | How it is connected | Settings |
|---|---|---|
| Google | A Google OAuth client | `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`, in [Sign-in and keys](../configuration.md#sign-in-and-keys) |
| GitHub | A GitHub App | The six `GITHUB_APP_*` values, in [GitHub](../configuration.md#github) |
| Email and password | Built in, on by default | [Password sign-in settings](../configuration.md#password-sign-in-settings) |

A deployed server with no method on refuses to start.

## How a request is authenticated

For each API request that needs a signed-in user, the server uses the first of these that applies:

| Order | The request carries | It is handled as |
|---|---|---|
| 1 | `Authorization: Bearer` with an API token | The user who created the token, with that user's role. With the admin token (`EXTERNAL_API_TOKEN`), the existing user named in `X-User-Email`, with admin permissions. |
| 2 | The session cookie set at sign-in | The signed-in user, with the role the account has now |
| 3 | Neither | Nobody: the answer is 401. A `local` or `demo` server on SQLite answers as a demo viewer instead. |

- A request with a bearer token never falls back to the cookie, and cannot call a `DELETE` route.
- A role change applies from the next request. Resetting a password or deleting an account ends that user's sessions.

[Calling the API](../guide/en/14-api.md) shows how to create and send a token.

## Password sign-in

Email and password sign-in is a module that can be turned off or removed without touching Google and GitHub sign-in.
Its settings are in [Password sign-in settings](../configuration.md#password-sign-in-settings).

- **Sign-in and sign-up**: on by default. Anyone who reaches the server can sign up as a member unless `PASSWORD_SIGNUP_ENABLED` is `false`; `ALLOWED_EMAIL_DOMAIN` limits the addresses that may.
- **First admin**: set `INITIAL_ADMIN_EMAIL` and `INITIAL_ADMIN_PASSWORD` and start the server. Without them, the first account a Google or GitHub sign-in creates becomes the admin, once per database and only while no admin exists.
- **Lock**: 5 wrong passwords for one email within 15 minutes lock that email for 15 minutes.
- **Turning it off**: set `PASSWORD_AUTH_ENABLED` to `false`, after an admin who signs in with Google or GitHub exists. Sign-up and the first admin settings then do nothing.
- **Removing it**: the module is `backend/src/studio/password_auth/` and `frontend/src/auth/password/`; `backend/src/studio/main.py` and `frontend/src/auth/extensions.ts` connect it to the rest.
