# Real-data destinations, masking, roles and retention

The journey uses an HTTP server with synthetic endpoint receivers and the
local file audit sink.

## Sub-features

- The Mac mini and GCP compositions run the same deployment lifecycle against
  local stand-ins. The Cloud Logging sink preserves the coded audit contract.

- Real-data mode defaults to off. Listed destinations receive run traffic.
- Each refused destination receives zero calls. The audit sink records the refusal.
- The file sink preserves the coded audit-event contract.
- Both sign-in profiles isolate runners' threads and let admins read them and
  change settings. Automation signs in using the configured service identity.
- Synthetic reader results carry stable codes in the model, step log, recordings,
  memory, traces and audit. Only the owning source can look up its reader.
- The detector masks undeclared emails and warns, and startup rejects missing
  personal field declarations.

- Admin erasure works through HTTP and the command. Receipts recover across a
  process crash. Retention preserves masked saved cases.
- The GCP asynchronous trace stand-in leaves receipts pending. Rechecks retry
  late arrivals and alert when absence is inconclusive. The receipt survives a
  recheck process crash on each database.
- Set `TEST_DATABASE_URL` to exercise the SQLite and Postgres erasure contracts.

## How to get to it (user POV)

Configure the destination allowlist through the customisation dials and start
a synthetic reader run through the server.

## Driving it with verify.py

Run `uv run python .claude/skills/verify-agent-harness/scripts/verify.py drive real-data`.

## Gotchas

Use synthetic data and transports. The journey covers
`contract/real_data.py`, `contract/settings.py`, `contract/audit.py`,
`ports/file_audit.py`, `features/masking.py`, `agents/personal_sources.py` and their assembly in the harness and HTTP server.
