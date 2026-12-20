# Agent Harness web app

The Next.js app signs callers in and streams chat from the harness HTTP API.

## Run locally

Install Node.js 22, `uv` and `just`. From the repository root, set up the
locked dependencies once and start both services.

```sh
just setup
npm --prefix clients/web ci
just web-dev
```

Open **http://127.0.0.1:3000**, type a message and select **Send**. The app
uses a per-launch development API key, and the harness at
`http://127.0.0.1:8123` responds with a fixed scripted reply. Send **Publish the demo report** to try
an approval card and open the completed run from **Run history**. Both services
bind to loopback. This setup needs no cloud credentials, Ollama or Postgres.
Press Ctrl+C to stop both services. Run history lives in a temporary
SQLite database for the lifetime of the command.

To run the browser acceptance suite, see [Browser verification](#browser-verification).

## Server environment

| Setting | Purpose |
| --- | --- |
| `WEB_ORIGIN` | Public web origin, for example `http://127.0.0.1:3000` locally. Use HTTPS off loopback. |
| `HARNESS_URL` | Base URL of the harness HTTP service. |
| `HARNESS_AGENT` | Agent used for new chat runs. Defaults to `lead`. |
| `WEB_SIGN_IN` | Sign-in provider. Defaults to `google`. The Mac mini profile selects `tailscale`. |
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
for Google sign-in. Each browser receives an opaque HTTP-only session handle.

### Tailscale sign-in in the Mac mini profile

Use the web loopback launcher (`npm start`) with `WEB_SIGN_IN=tailscale` and the
tailnet HTTPS address as `WEB_ORIGIN`. Set `WEB_TAILSCALE_SERVE_MARKER` to a
private, randomly generated URL-safe token and set the Serve backend target to
`http://127.0.0.1:<web-port>/__serve/<marker>`. Serve adds the path prefix and
vouches for the requester through its identity headers. The launcher checks
the peer and prefix and strips the prefix before routing. The external app
URL stays at the root of the tailnet address.

Bind the harness to loopback with proxy-header rewriting disabled. Point
`HARNESS_URL` at that loopback listener and compose its app with
`create_tailscale_app`, the same `serve_marker` and an explicit mapping of
Tailscale login names to harness user and tenant IDs. Keep the marker in the
deployment's secret configuration. Each request is checked against the
mapping and authenticated without issuing a web session cookie.
[Tailscale Serve identity headers](https://tailscale.com/docs/features/tailscale-serve#identity-headers)
· [ADR 0238](../../docs/adr/0238-prove-the-tailscale-serve-hop.md)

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

## Client tools

To enable the report controls for an agent, add `client_tools: [snapshot, act,
query]` to its frontmatter. Chat supplies the AG-UI tool schemas when it starts
the run. Snapshot lists registered targets, query reads one target, and act
invokes a registered click, type or choose operation. The server treats other
offered tool names as mutating by default.

The server waits up to `client_tool_timeout_s` seconds (600 by default). Set
`client_tool_approval: true` to require an exact-call approval before an act
can be granted. Each browser page uses a separate session. The starting page
gets a brief chance to reserve each act before another page can claim it. Once
an act has a holder, a missing reply leaves the result uncertain and the run continues at
the deadline without granting that call to another page.

Direct AG-UI clients send `X-Client-Session` on stream and result requests and
can supply their tool definitions as URL-encoded JSON in `X-Client-Tools`.
Omitting that header asks to use the definitions pinned by the run.
`X-Client-Session-Id` can carry the public hex digest of the session token prefixed with `sha256:`
so the token itself stays out of the grant event. A client executes `act` only
when `client_tool_execution` grants it the matching call and public session.
Results are standard AG-UI tool messages in the existing resume request.

## F1 security checks

Production pages send an enforced Content Security Policy. Next.js renders
each page with a fresh script nonce. Styles, images, fonts and browser
connections are limited to the app origin, with nonce-bearing framework styles
also allowed. The policy blocks framing, plugins and base URL overrides.
Sign-in starts with a same-origin POST that redirects the browser to the
configured OIDC provider. The document policy leaves form navigation available
for that redirect, including providers that publish the authorization endpoint
on a different origin than the issuer. API responses forbid active content.
Development mode leaves the page policy off for Next.js development tooling.

Each protected page checks the selected sign-in provider during rendering. The proxy
checks request credentials and restricts forwarded methods, paths and headers. The
harness checks the caller and tenant for each protected resource. Mutation
handlers check the request origin and browser fetch metadata. The OIDC
callback consumes a single-use server-side flow with state, nonce and PKCE.
Session cookies are HTTP-only, SameSite=Lax, and Secure on HTTPS. The web
server holds the provider credential and replaces caller-supplied identity
headers with the authenticated session's identity. The model key is available
only to the local Python harness in the browser fixture.

The review follows [Vercel's CSP guidance](https://vercel.com/docs/cdn-security/security-headers)
and [Next.js authorization and caching guidance](https://nextjs.org/docs/app/guides/backend-for-frontend).
U94 checks the emitted production policy and signs in and streams chat with
zero CSP violations. U87, U88 and U95 check expired and invalid sessions,
cross-tenant reads and mutations, cross-origin rejection, production refusal of
development keys and browser-visible credentials.

## Browser verification

Run `just f1-browser` after `just f1-browser-install`. The PR gate runs the
full scripted browser suite, including card approval, client action recovery
after closing the tab, and run history. The **F1 browser nightly** workflow
runs the same journey against a real model using the repository's server-side
`OPENAI_API_KEY` secret. A missing key fails the job with a summary, and only
an actual Playwright pass satisfies the live verdict. Both workflows retain
the Playwright report as evidence.
