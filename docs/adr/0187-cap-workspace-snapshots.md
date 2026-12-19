# 0187 · Cap the initial workspace snapshot

Status: accepted by Mi on 2026-12-19 in #211. Closes open edge 2 of ADR 0104.

- Reject a folder whose copied files exceed the configurable total of 16 MiB by default. Count the raw file bytes before any sandbox write. Reason: bound the initial log entry's file payload while keeping the original bytes available to rebuild a lost sandbox.
- Accept `workspace: {folder: project, max_bytes: 16777216}` in addition to the folder shorthand. Agents sharing a workspace agree on the limit. Reason: every agent in the run uses the same initial copy.
