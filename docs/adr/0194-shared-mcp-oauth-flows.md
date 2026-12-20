# 0194 · Share pending MCP OAuth flows between server processes

Status: implemented for #239, following the 20 December pre-deploy grilling.

- Persist a pending flow in the harness database on SQLite and Postgres. Reason: any replica with the same configuration and credential resolver can receive the callback after the original process exits.
- Seal the PKCE verifier and the SDK's discovered exchange context with the tenant's existing token key, binding the payload to the server, user, tenant and state. Reason: the callback needs the exact verifier and client and issuer details from authorization, and those credentials belong only to that flow.
- Replace an earlier pending flow for the same server, user and tenant. Consume a live flow in one caller-scoped database statement before exchanging its code. Reason: concurrent callbacks must exchange the code at most once, and requests from another caller must leave the flow available to its owner.
- Expire flows after ten minutes. Sweep expired rows on OAuth requests and in the existing retention job. Reason: abandoned flows should disappear even when there is no later OAuth traffic.
- Use the pinned MCP SDK for discovery, registration, PKCE, issuer validation and the token exchange. The adapter builds the browser redirect at the handoff and closes discovery before returning it. Reason: the SDK's interactive callbacks keep the verifier on the coroutine's stack and cannot resume it on another process.

The existing routes and configuration remain the ones recorded in [ADR 0119](0119-credentials-broker-as-built.md). The separate spec PR records them in the public interface.
