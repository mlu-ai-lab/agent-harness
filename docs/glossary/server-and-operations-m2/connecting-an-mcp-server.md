**Connecting an MCP server**:
A user's one-time OAuth authorization of an MCP server, started with `POST /mcp/{server}/authorize` and finished with `POST /mcp/oauth/callback`. It stores that user's tokens, sealed with their tenant token key; a run only uses and refreshes them, and fails with a missing credential when there are none (ADR 0119).
_Avoid_: login (the user is already signed in to the harness)
