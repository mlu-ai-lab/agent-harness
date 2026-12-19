# 0169 · Grade Repo Q&A on citation provenance and source coverage

Implements #340.

- Grade cited line ranges against successful root-agent reads in the run record. Reason: the same checks can score a saved run with no model call or checkout access.
- Require each case's named source files and ADRs to appear in backed citations. Reason: a read alone or a plausible citation from an unrelated part of the repository should earn no coverage.
- Use the normal eval runner with 15 development and five held-out questions. Reason: the existing runner provides isolated trial state, pass rates and actual model cost while the source tools read the checkout's commit.
