# Real-data destination and role checks

The journey uses an HTTP server with synthetic endpoint receivers and the
local file audit sink.

## Sub-features

- Real-data mode defaults to off. Listed destinations receive run traffic.
- Each refused destination receives zero calls. The audit sink records the refusal.
- The file sink preserves the coded audit-event contract.
- Both sign-in profiles isolate runners' threads and let admins read them and
  change settings. Automation signs in using the configured service identity.

## How to get to it (user POV)

Configure the destination allowlist through the customisation dials and start
a synthetic reader run through the server.

## Driving it with verify.py

Run `uv run python .claude/skills/verify-agent-harness/scripts/verify.py drive real-data`.

## Gotchas

Use synthetic data and transports. The journey covers
`contract/real_data.py`, `contract/settings.py`, `contract/audit.py`,
`ports/file_audit.py` and their assembly in the harness and HTTP server.
