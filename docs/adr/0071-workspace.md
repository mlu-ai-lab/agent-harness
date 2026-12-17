# 0071 · Workspace: the agent edits a copy, and an approved patch applies the changes once

Status: proposed for Mi's review in the building-blocks spec PR, 2026-12-17 (building-blocks grilling)

- The agent file's workspace folder is copied into the run's sandbox. The agent's file tools work on the copy, as `contained` tools borrowed from Harness `FileSystem` with its path patterns (#161). Reason: the agent can try things freely, and a crash or a bad edit never touches the real files.
- Changes reach the real files only through `apply_changes`: an `irreversible` tool that shows the patch in its approval request and applies it once, through the ledger. A patch that changed after approval needs a new approval. A real file that changed since the copy fails the apply. Reason: one reviewed, exact step is the only moment that changes the user's files (invariants 6 and 7).
- Harness's mount guard is a private code-mode protocol in 0.82, so the workspace uses `FileSystem`'s path patterns instead. Reason: borrow public names only.

Open edges: none beyond #161.
