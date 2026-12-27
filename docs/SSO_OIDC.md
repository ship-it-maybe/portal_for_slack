# Sign in with OpenID Connect

Portal supports one identity provider for the admin. [Create the first
local administrator](QUICKSTART.md#create-the-first-administrator) before enabling SSO and keep a local login for recovery.

## Register a client

Use a web client with the authorization code flow. For an admin at
`https://portal.example.org` the callback is
`https://portal.example.org/oidc/callback` with **no trailing slash**.

Read the issuer and endpoints from your provider's discovery document.
Use the exact issuer, including its path. Keep the client secret in your
secret store. In a local Compose installation use the untracked `.env`.

| Portal variable | Value |
| --- | --- |
| `OIDC_RP_CLIENT_ID` | Client ID. A nonempty value enables OIDC. |
| `OIDC_RP_CLIENT_SECRET` | Client secret |
| `OIDC_OP_ISSUER` | `issuer` |
| `OIDC_OP_AUTHORIZATION_ENDPOINT` | `authorization_endpoint` |
| `OIDC_OP_TOKEN_ENDPOINT` | `token_endpoint` |
| `OIDC_OP_USER_ENDPOINT` | `userinfo_endpoint` |
| `OIDC_OP_JWKS_ENDPOINT` | `jwks_uri` |

The default scopes are `openid email profile`. The default signing
algorithm is `RS256`. The provider must return a subject (`sub`), an email
address and a Boolean `email_verified` set to `true`.

## Test access

Apply the environment to all services. For the local preview run
`docker compose up -d --wait admin`. If you're already running the Slack
profile, use `docker compose --profile slack up -d` to apply the new
environment to those containers too. Keep a single listener.

1. Keep the local administrator signed in. In a private browser window,
   open `/oidc/authenticate/` and sign in with a test account.
2. A new account starts without staff access. In the administrator window,
   open **Team access → Employee accounts and permissions**. Find that
   account and [grant the required permissions and teams](SELF_HOSTING.md#admin-access).
3. Sign in again and check that the account can open only the expected
   teams. If login fails, compare the callback, issuer and verified email
   claim with the provider's configuration.

Portal matches identities by issuer and subject. A matching email alone
does not link a local administrator to an external account. If the provider
changes, review identity mappings before switching. Local password sign-in
remains available. To turn off OIDC, unset `OIDC_RP_CLIENT_ID` and recreate
the application processes.

[Back to operating Portal](SELF_HOSTING.md)

