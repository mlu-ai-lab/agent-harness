# 0232 · Host privately on the Mac mini and keep deployment pieces swappable

Status: proposed for Mi’s review (F2, 20 December 2026).

The first deployment profile runs the harness HTTP server and web app on the owner's Mac mini as loopback-bound launchd services that restart after a crash or reboot. Postgres runs in Docker, Doppler supplies secrets at startup, and Tailscale Serve publishes the web app only on the owner's tailnet. Provide an install command and an uninstall command.

Sign-in, secret loading, hosting and the notification sender are swappable. The shells use a configured server address, and Mac mini hosting assumptions stay in its deployment profile. The later GCP profile can select Google sign-in or Identity-Aware Proxy and load secrets from Secret Manager.

Reason: The owner can run the app privately now and reuse the same shells with a later GCP deployment.

Tickets: [#435](https://github.com/mlu-ai-lab/agent-harness/issues/435), [#438](https://github.com/mlu-ai-lab/agent-harness/issues/438).
