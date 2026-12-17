# 0081 · M2 split into M2a (a run as a service) and M2b (operations)

Status: proposed for Mi's review in the M2 spec PR, 2026-12-17 (M2 grilling)

- M2 is split in two. M2a, "a run as a service", is done when a run is started, approved, cancelled, given new input and resumed over HTTP. M2b, "operations", is done when a killed worker's run is finished by another (X7), a run is started on a schedule, an operator can inspect, fork and fix a run, and retention jobs run. Reason: each half has one demonstrable "done", as M1a and M1b had (ADR 0020).
- M2a takes S1, S2, S3, S4, K10, E4, D3 (`just resume`, #147), the shared Postgres pool (#110) and migrations (#92). M2b takes S5, S7 with version-tagged workers (#56), S8 with E2's replay from step k (#51) and S9. Reason: M2b's workers, triggers and inspector all sit on M2a's API, auth and migrations.
- Each half starts with its own T0 by Codex (#174, #180); the M2b T0 is blocked by M2a's, since it extends the same server stubs. Reason: the process in prd.md section 13.
- Tickets that need a building block wait for it through GitHub's blocked-by links: K10 and `just resume` on ask-the-user (#132), the workers on the sandbox (#160). Reason: K10 cancels the pause #132 reshapes, and a takeover reattaches or rebuilds #160's sandbox.
- Vertex in the nightly checks through Workload Identity stays parked until a GCP admin can set it up (bot-decided). T5 (#91) follows M2. Reason: nothing in M2 needs either.

Open edges: none beyond the tickets #174 to #181 and the reused #51, #53, #56, #92, #103, #110, #128 and #147.
