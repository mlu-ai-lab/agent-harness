# 0068 · Building blocks milestone, proved by three reference agents

Status: proposed for Mi's review in the building-blocks spec PR, 2026-12-17 (building-blocks grilling)

- A milestone called "building blocks" sits between M1b and M2. It takes seven blocks: sandbox (F7), workspace (F2), compaction (F4), large outputs (F5), memory (F3), guardrails and redaction (F6), and ask-the-user (F9, #132). Reason: every later agent needs these blocks, and none of them needs M2's server.
- K10 (cancel, timeouts, mid-run input) stays in M2. Planning (F16), background tools (F20) and the other F-items stay Later. Reason: K10 needs S1's API to send input, and the rest have no agent asking for them yet.
- Three reference agents in `examples/` prove the blocks: a coding agent (B1, #157), a recommender and data agent on synthetic data (B2, #158), and a chat assistant (B3, #159). Each is only markdown agent files plus `@tool` functions, with a live check (L3 to L5) and a verify journey (J1 to J3). Reason: a block is only useful if an agent author can turn it on without code. Three different agents catch a block shaped for one of them.
- A block is done only when at least two reference agents use it unchanged, through their agent files alone. Reason: one user can't show that a block is general. G6 keeps the agents free of harness internals.
- The reference agents come before the blocks: they start on today's harness, and each block ticket switches two of them over. Reason: the agents exist to test the blocks, so they must not wait for the blocks.
- T0 (#155) writes the milestone's acceptance tests first and blocks every other ticket. Reason: the process in prd.md section 13.

Open edges: none beyond the tickets #155 to #165 and #132.
