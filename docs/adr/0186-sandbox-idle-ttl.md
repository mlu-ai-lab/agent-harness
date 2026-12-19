# 0186 · Sandboxes expire after 24 hours of inactivity by default

Status: accepted by Mi on 2026-12-19 in #206. Closes open edge 3 of ADR 0096.

- Default the agent-file and SandboxExtension idle `ttl_s` to 86,400 seconds. Reason: runs paused overnight for approval can reuse their sandbox, and the sweep can reclaim sandboxes that stay idle longer.
