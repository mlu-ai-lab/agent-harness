# 0216 · F1 acceptance test boundaries

Status: proposed for Mi’s review in F1 T0 (#400).

- Use the public run, stream and resume routes for F22. Reason: the authenticated request, the persisted result and the AG-UI segment must agree on the same run and call.
- The test app sessions use the same S3 principal with distinct session identifiers. The test driver currently uses the `X-Client-Session` header and reads a `client_tool_execution` custom event with `toolCallId` and `sessionId`. Reason: tests must observe the durable ownership of a mutating call without inspecting ledger rows or requiring a second execution. The session driver is the place to update the transport binding if #412 supplies it through the authenticated web session.
- Use `client_tool_clock` at the server boundary, with the existing file clock in separate worker processes. Reason: deadline, restart and expiry cases can share time without wall-clock waits.
- Browser cases use semantic roles and labels against a local app, with `/api/harness` as the test proxy prefix and small browser-owned app components. The loopback issuer uses the existing fake signing authority and the scripted model runs through the real harness. Reason: browser tests cover real routing and state changes while keeping their requests deterministic.
- Detect explicit feature stubs after setup and enable Playwright’s strict expected-failure behavior on the scoped feature assertion or at successful completion. Reason: an early setup failure exits the job, and a formerly expected failure that now passes requires removing its marker.
- PRs run the scripted browser job under the aggregate `check`. The scheduled browser job selects a real model using server-side credentials and inspects the Playwright report for a genuine L7 pass. Reason: Playwright’s exit code also accepts expected failures and cannot by itself certify a live run.
