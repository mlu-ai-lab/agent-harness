# Agent Harness web app

The Next.js app signs callers in and streams chat from the harness HTTP API.
For local setup with Node 22, run `just f1-browser-install` from the repo root
to install the lockfile dependencies, build the app and install Chromium.
The app's `npm run dev` and `npm start` scripts run from `clients/web`. Both
bind to loopback. The start script serves the production build.

## Server environment

| Setting | Purpose |
| --- | --- |
| `WEB_ORIGIN` | Public web origin, for example `http://127.0.0.1:3000` locally. Use HTTPS off loopback. |
| `HARNESS_URL` | Base URL of the harness HTTP service. |
| `HARNESS_AGENT` | Agent used for new chat runs. Defaults to `lead`. |
| `OIDC_ISSUER` | OpenID Connect issuer. Defaults to `https://accounts.google.com`. |
| `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` | Credentials for the web OAuth client. Register `<WEB_ORIGIN>/api/auth/callback/oidc` as its redirect URI. |
| `WEB_DEV_API_KEY` | Optional S3 API key for a development-mode app on loopback. |

Configure the harness's S3 issuer, audience and tenant claim to match the
provider's ID token. With Google Workspace, configure S3 to use the authenticated
hosted-domain claim (`hd`) as the tenant identifier. Tokens without the configured
claim are refused by the harness. The app forwards the signed ID token as the
caller's bearer credential.

App sessions live in the Node process and expire with the provider ID token.
Restarting the web process requires signing in again. Use a single Node process
for this setup. Each browser receives only an opaque HTTP-only session handle.

Chat keeps its outbox cursor for the active run in the open tab. It reconnects
to the same run after a network interruption and keeps listening when the
harness ends a segment at a pause.

At a pause, use the cards in chat to answer a question, approve a tool call,
or deny it. The card sends its action through the authenticated resume route and
chat follows the next segment of the same run. Reloading the tab reopens the
current run and rebuilds the active cards from its event stream.

After starting a run, open **Run history** to see its thread's runs and statuses.
Select **Open run** to replay a run's chat. The thread and run stay selected
after reload. The harness authenticates the run list and the stream for each
request.
