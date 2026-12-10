# 0031 · The third-party "Graphify Formal Verification" check never blocks a merge

Status: proposed for Mi's review in the M1a spec PR, 2026-12-10 (M1a grilling)

- The "Graphify Formal Verification" check may report on PRs, but it is not part of CI and is not a required check. Reason: it is a third-party service outside our pinned toolchain, and our own model checking runs in `just formal`.
