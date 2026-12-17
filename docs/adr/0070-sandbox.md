# 0070 · Sandbox: Docker by default, E2B by config, rebuilt from its log, the contained risk level

Status: proposed for Mi's review in the building-blocks spec PR, 2026-12-17 (building-blocks grilling)

- Each run gets its own sandbox. Docker is the local default, through Harness `DockerContainerBackend`. E2B is chosen by config, through Harness `E2BSandboxBackend`. Both sit behind our `SandboxBackend` protocol (#160). Reason: Docker needs no account, and E2B runs where Docker can't.
- Crash safety uses option D. The sandbox's name comes from the run (`sandbox_name(thread_id, run_id)`). A resume reattaches to the sandbox of that name. Only when it is gone (a reboot, or another machine) does the run get a fresh sandbox, into which the run's finished sandbox commands are replayed in the order they finished. No model call is repeated. Reason: reattaching is cheap and exact. Replaying commands keeps the run's work without paying for model calls again.
- Sandbox commands get a new risk level, `contained`: they need no approval, and they can be replayed. A contained call goes through the ledger like a write, so a command killed mid-run is `unknown_outcome` and never runs twice blindly (invariant 6 is unchanged). `make_agent` fails closed without extensions that provide `"ledger"` and `"sandbox"`. This is a kernel change, and the sandbox ticket writes its own ADR and passes the crash suite (invariant 17). Reason: a sandbox command can't touch anything outside the run, so asking a human about each one adds cost and no safety.
- A sandbox has no network by default. Anything that leaves the sandbox (a network call, copying a file out) is a `write` or `irreversible` tool, through the ledger and approvals. Reason: `contained` holds only while nothing leaves.
- No secret enters a sandbox: no environment variable and no file. Reason: the Oct 2026 review adopted Deep Agents' rule (section 11).
- A sandbox is deleted when its run finishes, or after a timeout for a run that never finishes. Reason: Harness's backends keep a sandbox until someone destroys it.

Open edges: what a rebuild does when a replayed command's exit code differs (#160).
