# 0199 · Shared defaults for the harness

Status: implemented in #382.

- Read one optional `harness.toml` from the working directory or `HARNESS_CONFIG`, using the standard library and the existing Pydantic validation pattern. Reason: a shared default can serve the CLI, HTTP process and worker without a new dependency or a new configuration requirement.
- Environment settings override the file and explicit agent and deployment settings keep their precedence. Shared block values only fill fields on enabled agent blocks. Reason: existing deployments keep their configuration, and shared defaults do not enable new capabilities.
- Resolve the model's two output defaults when the adapter is built and use the same values for the request and its lost-call ceiling. Reason: recovery must account for the maximum output the provider could bill.
- Fill an undeclared MCP safe-tool list from the shared defaults for that server name. Reason: deployment policy can live centrally while explicit server lists and per-tool approval requirements keep their precedence.
