# T0 · acceptance tests (Codex, once per milestone)

Create an Orca worktree from the T0 issue, choose Codex, and give it:

```
Implement ticket T0 (GitHub issue #<n>) for milestone <M> from docs/test-plan.md and prd.md. Follow AGENTS.md.
- Create the test layout and pytest markers (test plan section 2), shared fixtures (section 4, adapted from reference/prototype/step8, never imported), and interface stubs with the agreed signatures that raise NotImplementedError (section 3).
- Write every test the catalogue (section 5) schedules for <M>, each marked @pytest.mark.xfail(strict=True, reason="<ticket that will satisfy it>").
- Each test must fail for the right reason: a stub raising NotImplementedError, never an import error.
- Wire CI (.github/workflows/tests.yml) to run the fast suites and the crash suite.
- Do not implement any production logic. Open a PR; say Codex wrote it.
```

Mi reviews this PR like the spec: these tests are the definition of done.
