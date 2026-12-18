# User Settings

User Settings holds the user's LLM API keys, Studio API tokens and password.
It opens with **Settings** in the user menu at the top right.

![User Settings](images/user-settings.png)

## API Keys

The provider keys used to call models.
The **Models** list of **Add runs** only shows models of providers the user has a key for.
**Add provider** adds a key, and **Replace** changes it.
**Verify and save** checks that the provider accepts the key before saving. If the check fails, nothing is saved and the current key stays.
If only the provider name or the **Issuing account** changes in **Replace**, the button becomes **Save** and saves without a check.

| Field           | Content                                                                                                                                                                                                            | Limits                                                                                                                                                       |
| --------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Provider        | The provider name. It becomes the prefix of model names, shown as `provider/model` when running (for example `openai/gpt-5.2`)                                                                                     | Required. Starts with a lowercase letter or digit and uses only lowercase letters, digits, `.`, `_` and `-`, up to 50 characters. One key per provider       |
| API key         | The key the provider issued. After saving, only its last 4 characters show                                                                                                                                         | Required when adding, up to 500 characters. Left empty in Replace, the current key is kept                                                                   |
| Base URL        | The provider's API endpoint. For anthropic, openai and openrouter, an empty value uses the official endpoint                                                                                                       | Other providers need an address starting with `http://` or `https://`. Up to 500 characters                                                                  |
| Issuing account | The email of the Claude account that issued the key. When the Base URL is the official endpoint, the cost of Claude Code runs by Agent Studio is counted under this account. Shown only for the anthropic provider | Required for anthropic. No commas, `=` or spaces. An existing key saved without an email keeps working, but the email must be added when the key is replaced |

| Result                         | Message                                                                           |
| ------------------------------ | --------------------------------------------------------------------------------- |
| The provider rejects the key   | "{provider} rejected this key. Check the key and enter it again."                 |
| The provider cannot be reached | "Could not connect to {provider}. The key was not saved. Please try again later." |

After saving, only the last 4 characters of the key show.
Renaming a provider in Replace does not change the model names of runs already created.
To delete a key, click **Delete**, then **Confirm delete**.

## Studio API Tokens

A token calls the Studio API from scripts or the CLI.
See _Calling the API_ for how.

| Field       | Content                                                                                                       | Limits                                                                                                       |
| ----------- | ------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------ |
| **Name**    | A name that shows where the token is used (for example `laptop-cli`)                                          | Required. Starts with a letter or digit and uses only letters, digits, `.`, `_` and `-`, up to 40 characters |
| **Expires** | How long it lasts: 30 days, 90 days or 1 year. Defaults to 90 days. Requests with an expired token return 401 | Required                                                                                                     |

The token value is shown only once, right after it is created.
Up to 5 unexpired tokens are allowed. At 5, **Create token** is disabled.
Two tokens cannot have the same name.
To delete a token, click **Revoke**, then **Confirm revoke**.

## Password

Password sign-in is used by the first Admin set at install time, accounts an Admin adds and accounts created through **Sign up**. Users who sign in with Google or GitHub have no password.

This section is shown only to users who sign in with a password.
It also shows when the password was last changed.

1. Click **Change password**.
2. Enter **Current password** and **New password**, then click **Change password**.

| Field                | Content              | Limits                                                              |
| -------------------- | -------------------- | ------------------------------------------------------------------- |
| **Current password** | The current password | Required                                                            |
| **New password**     | The new password     | Required. 12\~128 characters. Cannot be the account's email address |

After a change, this browser stays signed in and every other browser is signed out.
Five failed password attempts within 15 minutes lock sign-in for 15 minutes. Wrong entries of **Current password** count toward this limit. An Admin password reset lifts the lock at once. A forgotten password is reset by an Admin (_Settings › Users › Resetting a password_).
