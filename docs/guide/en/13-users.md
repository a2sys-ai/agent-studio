# Users

Users is where Admins add users and manage their roles.
It opens with **Users** in the user menu at the top right, and only Admins see it.

![Users](images/users.png)

Choosing admin, member or viewer under **Role** on a user's row applies at once, without a confirmation.
The Sign-in column shows whether the user signs in with a password, Google or GitHub. GitHub users show as `@login` in the Account column.
For what each role can do, see _Sign in_ below.

There must always be at least one Admin. When there is only one, that user's **Role** is disabled.
Changing it requires making another user an Admin first.

## Sign in

Agent Studio is not an online service: it is self-hosted, and its accounts are kept on the installation.

![Sign in](images/login.png)

Sign-in offers the methods the installation turned on: email and password, a Google account or a GitHub account (**Sign in**, **Continue with Google**, **Continue with GitHub**). After sign-in, the _GYM › [Experiments](/experiments)_ screen opens.

- Email and password: used by the first Admin set at install time and by accounts an Admin adds in _Settings › Users › Adding a user_. Users who sign in with Google or GitHub have no password. Five failed attempts within 15 minutes lock sign-in for 15 minutes. When an Admin resets the password, the lock is lifted at once.
- A person without a password account can create a Member account with **Sign up** under the sign-in form, by entering a Name, Email and Password. If the installation limits sign-up to an email domain, only addresses at that domain can sign up. If **Sign up** is not shown, sign-up is turned off, and an Admin has to add the account.
- Only an Admin can reset passwords, and only Admins see the **Users** menu. The first Admin cannot reset their own password on screen. If they forget it, the operator sets `INITIAL_ADMIN_PASSWORD` in the server settings to a new password, different from the last value applied, and restarts the server. Restarting with the same value keeps the old password and the lock. The new value unlocks the account, deletes its personal API tokens and signs it out of every browser.
- Google: if the operator set a domain, only accounts in that domain can sign in.
- A user who signs in with Google or GitHub for the first time becomes a Member. In an installation with no Admin yet, the first user who creates an account with Google or GitHub becomes Admin. This happens only once per installation.

Each user's role shows next to their name in the user menu at the top right.

| Role   | Permissions                                                                 |
| ------ | --------------------------------------------------------------------------- |
| Admin  | Full access, including adding users, changing roles and publishing datasets |
| Member | Creating and running Experiments and agents                                 |
| Viewer | Read-only access                                                            |

An Admin changes roles in _Settings › Users_.

## Adding a user

For password sign-in, an Admin adds the user directly. Users can also create a Member account themselves with **Sign up**.

1. In Users, click **Add user**.
2. Fill in the fields and click **Add user**.
3. The Admin gives the user the email and initial password entered here, and the user signs in with them. The added email becomes password-only, so the Google account with the same email cannot sign in. The user can change the initial password after signing in, in _Settings › User Settings › Password_.

| Field                | Content                                     | Limits                                                                                       |
| -------------------- | ------------------------------------------- | -------------------------------------------------------------------------------------------- |
| **Name**             | The user name shown on screen               | Required. 1\~200 characters                                                                  |
| **Email**            | The email used to sign in                   | Required. Of the form `name@example.com`, up to 320 characters. Must differ from other users |
| **Role**             | admin, member or viewer. Defaults to member | Required                                                                                     |
| **Initial password** | The password for the first sign-in          | Required. 12\~128 characters. Cannot be the email address                                    |

## Resetting a password

On the row of a user who signs in with a password, click **Reset password** and enter a **New password**.
The user is signed out of every browser and any sign-in lock is lifted. Their API tokens are kept.

- An Admin's own row has no **Reset password**; an Admin changes their own password in _Settings › User Settings › Password_.
- Users who sign in with Google or GitHub have no button.

## Deleting a user

On a user's row, click **Delete**, check what is removed and what stays, and click **Delete**.

- Removed: the account, its API keys and API tokens. The user is signed out of every browser.
- Kept: Experiments, Agents and Runs the user created. They still show the user as creator.
- Each Experiment's Owner and Editors are kept by email. If an account with the same email is created again, by sign-up, sign-in or **Add user**, they apply to it again, as far as its role allows.
- An Admin's own row has no **Delete**; another Admin deletes that account. The last Admin cannot be deleted.
