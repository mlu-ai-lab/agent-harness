# 0269 · Keep trace IDs for erasure rechecks

Status: proposed for #479.

Before removing a matching session's checkpoints, save the trace IDs of its
runs for the erasure. The generic GCP profile uses metadata-only traces and a
Langfuse project scoped to its tenant. The adapter submits trace deletion
through the pinned SDK and checks the project's Observations v2 API for those
IDs. Record an observed trace before asking Langfuse to delete it, so a later
recheck can report a cumulative count even after a process dies.

Reason: Metadata-only spans can arrive after the harness has erased the
checkpoints that linked them to a reader.
