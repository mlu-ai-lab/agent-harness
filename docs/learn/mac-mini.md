# Run privately on a Mac mini
For the separate Google Cloud profile, see [Run privately on Google Cloud](gcp.md).

The harness and web app listen on loopback. Tailscale Serve
publishes the web app over HTTPS to your tailnet. Use that address in a
browser or in the Apple shells.

## Prepare the Mac

1. Sign in to the Mac account that will run the services. Install Docker
   Desktop, Tailscale, Doppler CLI, Node.js 22, `uv` and `just`. Start Docker
   Desktop and enable **Start Docker Desktop when you sign in**.
2. Sign in to Tailscale on the Mac and on your client devices. Enable MagicDNS
   and HTTPS certificates and allow clients to reach the Mac on your chosen
   HTTPS port in the tailnet policy. [Tailscale Serve setup](https://tailscale.com/docs/features/tailscale-serve)
3. In **System Settings → Energy**, enable **Prevent automatic sleeping when
   the display is off**. After reboot, sign in to let the launch agents and
   Docker Desktop start. [Apple sleep and wake settings](https://support.apple.com/guide/mac-help/mchle41a6ccd/mac)
4. Check out the release in a permanent directory and run `just setup` at
   the repo root. Put Node.js 22 first on PATH for the web build, then run
   `npm --prefix clients/web ci` and `npm --prefix clients/web run build`.
   The installer searches PATH and the Homebrew `node@22` locations for
   Node.js 22. If you use a version manager, you can set `MAC_MINI_NODE`
   to the absolute path of its Node.js 22 binary. The web service runs
   the resolved binary after reboot.

## Install and check

Run `doppler login` on the Mac with access to the Doppler project and its
`prd` environment. The installer uses a dedicated `prd_mac_mini` config in
`agent-harness`. Set `MAC_MINI_DOPPLER_PROJECT` at install time to select a
different project. The project needs an existing `prd` environment.
The services use the selected project and config explicitly at every
start. [Doppler CLI setup](https://docs.doppler.com/docs/cli)

The installer fills in settings for the counter example agent, generates
a Postgres password and a Serve marker, records the checkout's commit, and
uses the Mac's Tailscale name and signed-in identity to set up the origin
and login mapping. It preserves the password and marker across reinstalls.
Fill in **`OPENAI_API_KEY`** in the dedicated config for the default OpenAI
model, then rerun install. For another model, set `HARNESS_MODEL` and
pass its required credential name as `MAC_MINI_PROVIDER_KEY` when installing.

When assembling a real-data deployment, include a `role` of `runner` or
`admin` alongside `user_id` and `tenant_id` in each allowed
`TAILSCALE_IDENTITIES` entry. Sign-in uses that role after Serve verifies the
login.

| Install setting | Default |
| --- | --- |
| `MAC_MINI_SERVER_PORT` | 8123 |
| `MAC_MINI_WEB_PORT` | 3000 |
| `MAC_MINI_DATABASE_PORT` | 54339 |
| `MAC_MINI_HTTPS_PORT` | 8443 |

Use free ports. For example, when web port 3000 and Serve HTTPS port
8443 are in use, choose alternatives such as 3100 and 10000. The installer
reports collisions and leaves existing Serve routes in place.

    profile="$HOME/Library/Application Support/Agent Harness"
    label=com.agent-harness.personal
    MAC_MINI_WEB_PORT=3100 MAC_MINI_HTTPS_PORT=10000 just mac-mini-install "$profile" "$label"
    just mac-mini-check "$profile" "$label"

Rerun `just mac-mini-check` after signing back in following a reboot.
It uses the installed ports, checks both services, verifies the private
Serve mapping, and requires the HTTPS endpoint to return Agent Harness
web health. Logs are in the profile directory.

On a separate client Mac, substitute the installed HTTPS address from
`WEB_ORIGIN`. Run the first command while connected to Tailscale. On
that client, disconnect Tailscale while keeping internet access, run
the second command, then reconnect and repeat the first command.

    just mac-mini-probe tailnet https://your-mac.your-tailnet.ts.net:10000
    just mac-mini-probe off-tailnet https://your-mac.your-tailnet.ts.net:10000

On iPhone, open the app on the tailnet, disconnect Tailscale while
keeping Wi-Fi or mobile data on, and load the same URL in a new browser
tab. It should fail to connect. Reconnect and confirm the app loads.

## Enable run notifications

Enable the Push Notifications capability for the bundle ID in the Apple Developer
account. Set these values in the Doppler config for the Mac mini. The APNs key
is the key for push delivery, distinct from the App Store Connect upload key.

| Setting | Value |
| --- | --- |
| `APNS_KEY_ID` | Apple push key ID. |
| `APNS_TEAM_ID` | Apple Developer Team ID. |
| `APNS_KEY` | Raw multiline contents of the Apple push `.p8` key. |
| `APNS_TOPIC` | iOS bundle ID, `com.agentharness.harnessshell-ios` for this project. |
| `APNS_MAC_TOPIC` | Optional override of the Mac topic, `com.agentharness.harnessshell-macos`. |
| `APNS_SANDBOX` | Set to `1` for development-signed builds. Leave unset for production builds and TestFlight. |
| `HARNESS_NOTIFICATION_TYPES` | Optional JSON, such as `{"finished":false}`. Each of `approval`, `answer`, `finished` and `failed` defaults to enabled when APNs is configured. |

Restart the Mac mini services to pick up the settings. In the Apple shell, open
the hosted app, then choose **Settings → Enable Notifications** and allow alerts.
Start a run that needs approval from the shell, wait for the alert, then tap it
and confirm it opens that run. Record the real iPhone result on issue #441.
Apple handles delivery to the device on a best-effort basis.

## Change the agent or uninstall

For your own agents, set `HARNESS_AGENTS_DIR` to the absolute path,
`HARNESS_AGENT` to the web app's agent name and `HARNESS_TOOL_MODULES`
to any space-separated tool modules it needs. For a different login
mapping, set `TAILSCALE_IDENTITIES` in Doppler. Clear `WEB_ORIGIN`
before reinstalling if the Mac's Tailscale hostname changes.

    just mac-mini-uninstall "$profile" "$label"

Uninstall removes the recorded Serve route and launch agents and stops
the Postgres container. It retains the named Docker volume, deployment
config and logs. With legacy installs that lack a recorded route
identity, inspect the old Serve route before reusing its port. To
update, uninstall, check out the new release, rebuild and reinstall
with the same profile directory, label, port choices and Doppler project.
