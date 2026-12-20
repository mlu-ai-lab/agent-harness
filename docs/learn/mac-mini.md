# Run privately on a Mac mini

The Mac mini runs the harness and web app on loopback. Tailscale Serve
publishes the web app over HTTPS to your tailnet. Use that HTTPS address
in a browser or in the Apple shells.

## Prepare the Mac

1. Sign in to the Mac user account that will run the services. Install
   Docker Desktop, Tailscale, Doppler CLI, Node.js 22, `uv` and `just`.
   Start Docker Desktop and enable **Start Docker Desktop when you sign in**.
2. Sign in to Tailscale on the Mac and your client devices. Enable MagicDNS
   and HTTPS certificates in the Tailscale admin console. Allow your client
   devices to reach the Mac on TCP 8443 in your tailnet policy. Run
   `tailscale status --json` on the Mac and use its `Self.DNSName` without
   the trailing dot. HTTPS port 8443 must be free on Serve. [Tailscale Serve setup](https://tailscale.com/docs/features/tailscale-serve)
3. In **System Settings → Energy**, enable **Prevent automatic sleeping when
   the display is off**. The launch agents and Docker Desktop start after
   this Mac account signs in. After each reboot, sign in and leave the
   session running. [Apple sleep and wake settings](https://support.apple.com/guide/mac-help/mchle41a6ccd/mac)
4. Clone the repo into a permanent directory and check out the release you
   intend to run. Run `just setup` from the repository root.
5. Run `npm --prefix clients/web ci` and then `npm --prefix clients/web run build`.

## Set up Doppler

Create a dedicated Doppler config for this deployment. Set these values in
Doppler's dashboard.

| Setting | Value |
| --- | --- |
| `WEB_ORIGIN` | `https://<mac-name>.<tailnet-name>.ts.net:8443`, with no trailing slash. |
| `WEB_TAILSCALE_SERVE_MARKER` | A private random token of at least 32 URL-safe characters. Generate it locally with `openssl rand -hex 32` and paste it into Doppler. |
| `TAILSCALE_IDENTITIES` | JSON that maps each allowed Tailscale login to a harness user and tenant, for example `{"you@example.com":{"user_id":"owner","tenant_id":"personal"}}`. |
| `POSTGRES_PASSWORD` | A unique random password for the local Postgres database. Keep it stable across reinstalls that use the same database volume. |
| `HARNESS_AGENTS_DIR` | Absolute path to the directory with your agent Markdown files. |
| `HARNESS_AGENT` | Name of the web app's agent, for example `lead` for `lead.md`. |
| `HARNESS_MODEL` | Model for the harness, for example `openai:gpt-4.1-mini`. |
| `OPENAI_API_KEY` | Your provider credential when using that OpenAI model. For another provider, set the credential it requires. |
| `HARNESS_TOOL_MODULES` | Optional space-separated import paths for your agent's Python tool modules. |
| `HARNESS_CODE_VERSION` | Set to the deployed commit SHA so the server runs a worker that can recover compatible interrupted runs. |

From the repo directory, configure the Doppler CLI under the same Mac
account that starts the services. The services fetch the config at every start.

1. Run `doppler login`.
2. Run `doppler setup --project YOUR_PROJECT --config YOUR_CONFIG` with your
   dedicated project and config names.

[Doppler CLI setup](https://docs.doppler.com/docs/cli)

## Install and check

Run these commands in the same checkout. Use a persistent profile directory
and the same launchd label prefix each time. Local ports 3000, 8123 and
54339 must be available.

1. `just mac-mini-install "$HOME/Library/Application Support/Agent Harness" com.agent-harness.personal`
2. `just mac-mini-check "$HOME/Library/Application Support/Agent Harness" com.agent-harness.personal`

Reboot, sign in and rerun `just mac-mini-check` with the same arguments.
A successful check confirms both services respond and the Serve route is
private. The profile directory also holds `server.log` and `web.log`.

From a client Mac with a checkout, while connected to your tailnet, substitute
your configured address in the commands below. Use the same client and URL
for both observations. On the client only, disconnect Tailscale while
keeping internet access. Run the second command, then reconnect and repeat
the first command to confirm the service stayed up.

1. `just mac-mini-probe tailnet https://your-mac.your-tailnet.ts.net:8443`
2. `just mac-mini-probe off-tailnet https://your-mac.your-tailnet.ts.net:8443`

For a browser check from an iPhone, first open the app on the tailnet. Turn
off Tailscale on the iPhone, keep Wi-Fi or mobile data on, and load the same
URL in a new tab. It should fail to connect. Reconnect Tailscale and confirm
the app loads again.

## Uninstall or update

1. `just mac-mini-uninstall "$HOME/Library/Application Support/Agent Harness" com.agent-harness.personal`

This removes the profile's Serve route and launch agents and stops the
Postgres container. The named Docker volume and profile directory retain the
run data and logs. To update, uninstall from the old checkout, update the
checkout and the code version in Doppler, then build and install again using
the same directory and label prefix.
