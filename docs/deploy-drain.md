# Deploy and drain version-tagged workers

Use an immutable release identifier such as a commit SHA for
`HARNESS_CODE_VERSION`. Set it on the processes that submit runs, on every
worker running that release, and in the operator shell when you fork. Use the
same Postgres database and schema for the overlapping releases.

In the Postgres worker runner, pass the existing Harness host to `Worker`.

```python
import os

from server.worker import Worker

code_version = os.environ["HARNESS_CODE_VERSION"]
worker = Worker(harness.host, harness.host.backend.leases, code_version=code_version)
await worker.serve()
```

Call `worker.drain()` on the worker's event loop when the supervisor requests a
drain. A worker started solely to drain an old release can use
`await worker.serve(drain=True)`. Keep the process and its database access
available until `serve` returns. Each worker holds a dedicated Postgres session
for presence, so its connection must support session-level advisory locks.
Restart a worker if its presence session is lost.

1. Bring up workers running the new code with the new version.
2. Switch producers using `server.worker.submit` to the new release. Pass
   their `HARNESS_CODE_VERSION` as `code_version` and let outstanding
   submissions from the old producers finish.
3. Signal the old workers to drain. They finish queued runs of their version and
   wait for their version's held leases, including leases eligible for takeover
   after expiry. A run that pauses releases its lease and lets drain proceed.
4. Confirm the old worker loops returned before removing the old release.
   If a worker dies with work outstanding, run another worker from that same
   release to pick it up after lease expiry.

Use `server.worker.answer` for worker-backed pauses after validating the
thread's owner. An answer accepted during drain queues the run on its existing
version. Once the last matching worker is gone, the error includes the command
to fork from the paused turn. Use the new release and point `HARNESS_DATABASE`
at the run's database.

```sh
just inspect <thread> --json
just fork <thread> --from <last-step> --json
```

Answer any approval or question the fork asks on the **new** thread. The fork
reuses the saved turns and records the new deployment version. An untagged
legacy pause can also move into a versioned deployment through a fork.

SQLite runs inline and records tagged starts and forks locally. Resume a tagged
SQLite pause with the same release, or fork it from the new release. Set `HARNESS_CODE_VERSION` on the Postgres run API to queue HTTP starts, webhooks
and pause answers. Run a matching worker separately, or launch it beside the
routes with `create_app(harness, auth=auth, run_worker=True)`. An unversioned
Postgres API continues to launch runs inline.

## Bound HTTP request bodies

The HTTP app limits request bodies to 8 MiB (8,388,608 bytes) by default.
Set `HARNESS_MAX_REQUEST_BODY_BYTES` to a positive integer on every API
replica to override the default. The app reads the setting when it starts and
returns HTTP 413 when a declared length or the bytes read exceed the limit.

Configure the public gateway or reverse proxy to enforce a body-size limit
for both fixed-length and streamed requests. Match the app's limit so the
gateway can reject oversized bodies before forwarding them. A lower gateway
limit also lowers what clients can send. To support the full 5 MiB inline image
allowance, leave room for about 6.67 MiB of base64 data plus the JSON envelope
and prompt text. The default allows that overhead.
