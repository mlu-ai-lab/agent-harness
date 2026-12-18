# 0131 · Prompt cache observation and recordings

Status: proposed in #222, implementing ADR 0116.

- Apply the unified cache setting at each fallback candidate. Reason: candidates can differ in cache support.
- Include the named candidates' cache settings in the E2 request hash and save those settings with the recording. Reason: replay can reconstruct the original hash without instantiating provider clients, and older recordings still validate against their original hash.
- Keep the warning detector's marks in the host process, scoped by run and agent effect path. Reason: diagnostics need no new durable state, and each worker establishes a new baseline after a process restart.
