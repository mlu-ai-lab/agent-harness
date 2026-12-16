# 0058 · Nightly live checks in CI: one pool for this repository, a Vertex-only account

Status: proposed on #55, 2026-12-10

- `.github/workflows/nightly.yml` runs `just ollama` then `just live` at 18:17 UTC every night and on `workflow_dispatch`, keeping `just live`'s defaults for `HARNESS_LIVE_MODEL` and `HARNESS_STRICT_OFF`. Reason: the nightly and Mi's machine then run the same command with the same models (ADRs 0042, 0056).
- Google identity comes from `google-github-actions/auth` with Workload Identity Federation and service account impersonation. No JSON key exists. Reason: ADRs 0022 and 0052 keep Claude on Vertex keyless; the action writes a short-lived external-account credential that the Anthropic SDK's Vertex client reads through Application Default Credentials.
- The project gets its own pool (`agent-harness-gh`), not the existing shared `github` pool. Its provider accepts only tokens whose `repository_id` and `repository` are this repository's. Reason: the condition and the eventual teardown then touch no other team, and the id check survives a rename or a re-created repository of the same name.
- The service account holds only `roles/aiplatform.user`. Reason: L1 calls Vertex AI and nothing else.
- The provider name, service account and project are repo Actions variables, not secrets. Reason: none is a credential, and a variable can be read in a job's `if`.
- A PR runs the workflow only when it changes `nightly.yml`. The job is skipped (not failed) on a fork's PR or before the variables exist, and no branch rule requires it. Reason: `workflow_dispatch` can't run a workflow that isn't on `main` yet, so a PR run is how a workflow change shows a green run before merge (CI1).
- The run's summary shows `just live`'s `live cost:` line and pytest's totals, even when a case fails. Reason: a nightly that spends money should say how much, where a reader of the run looks first.

Open edges: none new. The Google Cloud side (docs/setup/ci-identity.md) is Mi's to run, tracked on #55.
- Amended after the M1 retro (#55): a scheduled or manual run is skipped, not failed, until all three variables exist. Reason: the nightly was red every night from 11 December while the Workload Identity setup waited for a GCP admin, which would hide a real failure.
