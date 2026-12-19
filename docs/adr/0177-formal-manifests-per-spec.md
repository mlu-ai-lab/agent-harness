# 0177 · Keep formal checks and mutants in one manifest per spec

Status: accepted, 2026-12-19 (tooling). Closes the manifest open edge in ADR 0123 (#258).

- Keep a spec's checks, mutants and temporal properties in `models/<Spec>.toml` beside its TLA+ module. Reason: PRs that add entries for different specs edit different files.
- CostCap keeps `models/checks.toml` as its manifest. Reason: crash test X10 reads the cost-cap check directly at that path.
