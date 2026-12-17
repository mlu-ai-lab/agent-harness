# 0083 · Auth, tenancy and credentials: company OIDC, per-user API keys, an existing secret manager

Status: proposed for Mi's review in the M2 spec PR, 2026-12-17 (M2 grilling)

- The server verifies company OIDC tokens, the provider configurable (issuer, audience, JWKS URL), with a maintained library (Authlib or PyJWT), plus per-user API keys for scripts and CI, stored hashed (#176). This resolves prd.md open question 1. Reason: sign-in stays with the company's identity provider, and JOSE code is never ours.
- The user and tenant come from the token or key and fill `RunContext` (K6); a request never names them. Every store row carries its tenant and every query filters by it; another tenant's run is a 404. Each request writes an audit line. Reason: a run acts only for its verified caller, and a 403 would confirm the run exists.
- The credentials broker (S4) is a `CredentialResolver` reading per-user and per-tenant secrets from an existing secret manager by config: Google Secret Manager, AWS Secrets Manager or Doppler (#103). Reason: the company already runs one; a store of our own would be one more place for secrets to leak.
- MCP OAuth goes through the official `mcp` SDK; its tokens are stored encrypted per user and tenant. Secrets stay out of run state, recordings and traces (ADR 0049). Reason: the SDK tracks the MCP auth spec, and a per-tenant key keeps one tenant's tokens unreadable to another.

Open edges: none beyond #176 and #103.
