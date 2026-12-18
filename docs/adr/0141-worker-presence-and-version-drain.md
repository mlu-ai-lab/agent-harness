# 0141 · Code-version routing, worker presence and drain

Status: proposed for review in #56, 2026-12-18

- Bind a worker to one deployment version and record that version with new
  submissions and forks. Workers and producers pass their
  `HARNESS_CODE_VERSION` through the existing `code_version` argument. The
  release tag routes work independently of the agent's K9 version stamp.
- Reuse the existing Postgres run requests and add the same request store to
  SQLite for inline starts and forks. Existing Postgres tags stay readable.
  Legacy inline runs can fork onto a tagged release. Attributing older runs
  to a release requires knowing what ran them.
- Give each Postgres worker a dedicated session with shared advisory presence
  scoped to its schema and version. Postgres clears presence when the worker's
  session closes, including after a process kill.
- Serialize presence changes, answer admission and the final drain check with
  a per-version advisory lock. Save the answers and requeue the run in one
  transaction. An answer either commits before the last drainer checks for work
  or receives a fork command and leaves the pause untouched. The worker
  prunes closed responses against its current checkpoint so a late answer
  from an earlier pause cannot delete a response to a newer pause.
- Drain while any row of that version is queued or has a lease token. An expired
  lease is work for takeover. Release the lease after persisting a pause and
  before returning the pause. A worker killed as the caller sees that pause
  then leaves no lease behind for a drainer to wait on.
- Keep claiming and renewing through the lease store. The existing same-version
  selection applies before and after expiry, and each takeover still bumps the
  fence in the claim transaction.

The lease model checks `LeaseVersionMatches` across expiry and takeover.
Removing the version guard lets the waiting v2 worker take the expired v1
lease. U67 and X19 exercise version selection, drain and same-version
takeover across real worker processes.

The existing HTTP launcher and trigger routes have separate integration work
under #234 and #181.
