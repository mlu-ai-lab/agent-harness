# 0198 · Discard MCP stdio subprocess stderr

Implements #388.

- Pass the OS null device as the pinned MCP SDK's stdio diagnostic sink for every subprocess. Reason: arbitrary diagnostic output can include credentials, and the null device consumes it without buffering or storing it.
- Warn on a failed connection, session or shutdown using only the configured server name and the phase. Reason: operators can locate a failing integration without copying child output, exceptions, command arguments or environment values into the warning.
