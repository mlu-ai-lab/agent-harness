# 0146 · Server credential handles include the tenant

Status: proposed in the #240 PR, 2026-12-18. Supersedes the server's handle choice in ADR 0119.

- Server-created contexts use `tenant-user:<digest>`, where the digest is the lowercase SHA-256 hex of Python's default JSON serialization of `[tenant_id, user_id]` encoded as UTF-8. Reason: a structured pair keeps the identities distinct, and the fixed-length hex survives secret-manager character rules and Doppler's uppercasing.
- The broker requires literal `{kind}` and `{id}` replacement fields for tenant-user lookups and raises `CredentialMissing` before reading the store if either is absent. Reason: a custom template must preserve the namespace and full identity. The template vocabulary from ADR 0098 still applies.
- Provision or rotate each server user's secret at the new tenant-specific path. For example, the Google default is `tenant-user-<digest>-<name>`, the AWS default is `tenant-user/<digest>/<name>`, and the Doppler default is `TENANT_USER_<DIGEST>_<NAME>`. Reason: a new run cannot safely fall back to a path shared across tenants.
- Existing run checkpoints keep their saved handles (K6). At rollout, retire the old server per-user secret paths and restart unfinished runs that need those secrets. Reason: the old paths do not identify which tenant is entitled to the secret. The broker still supports explicit legacy handles for direct harness callers and `tenant:<id>` for tenant-level secrets.
