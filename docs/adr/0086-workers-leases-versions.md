# 0086 · Workers: our own Postgres lease table with fencing takeover; version-tagged workers

Status: proposed for Mi's review in the M2 spec PR, 2026-12-17 (M2 grilling)

- Runs wait in our own small Postgres lease table. A worker claims one with `FOR UPDATE SKIP LOCKED`, holds a short lease renewed every few seconds, and a worker that takes over an expired lease gets a higher fencing number (#53). No job-queue library and no workflow engine. Reason: the owner keeps control of the loop, and the table is a few queries.
- The fencing number is the thread's fence token (C6), so every write under the old lease already raises `StaleFence` (ADR 0060). A tool call the old holder already sent can still reach its service; that stays the known limit #123. Reason: one token, one check.
- On takeover the sandbox follows option D: reattach by run name, else rebuild by replaying the saved commands (ADR 0070; bot-decided, 85%). Crash test X7: a worker killed mid-run, the run finished by a second worker. Reason: the sandbox already survives a restart this way.
- Workers are version-tagged: each claims only runs stamped with its code version; on deploy old workers drain their runs, then stop (Temporal's worker-versioning idea, #56). A long-paused run moves to new code by `just fork --from <last step>` (S8). No state-upgrade functions are added; K8's existing `upgrades` and K9's `accept_new_version` stay. Reason: a run finishes on the code it started with, and moving it is an explicit fork, not a silent upgrade.
- Leases and version-tagged draining are guarantee changes: each ticket writes its own ADR, extends the formal fence model where it applies, and passes the crash suite. Reason: invariant 17.

Open edges: #123 (a stale holder's in-flight tool call) stays open; #53's ADR says how leases change its window.
