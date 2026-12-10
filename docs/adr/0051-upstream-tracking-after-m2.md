# 0051 · Upstream tracking (T5) moves to after M2

Status: proposed for Mi's review in the M1b spec PR, 2026-12-10 (M1b grilling). Supersedes ADR 0020's line placing T5 in M1b.

- Renovate and the weekly `vendor.toml` upstream-diff job (T5, test V1) are deferred to after M2. Reason: M1b's work is storage and visibility, and dependency PRs need the nightly live checks and a stable conformance set first.
- M1b keeps the T3 conformance tests (P1–P6), so a manual dependency bump is still gated. Reason: AGENTS.md already requires a bump to pass the conformance tests and the crash suite.
- Until then, GitHub's security alerts (Dependabot alerts, no update PRs) report vulnerable dependencies. Reason: security fixes shouldn't wait for T5.

Open edges: schedule T5 in the milestone after M2.
