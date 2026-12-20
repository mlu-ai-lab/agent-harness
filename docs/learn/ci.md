# Continuous integration

The `tests` workflow reports the required `check` and `formal` jobs on pull
requests and merge groups. The F1 scripted browser suite runs independently
of the Apple jobs. A clean path skip of Apple UI tests satisfies `check`.
A failed change detector or a failed or cancelled Apple run fails `check`.

## Apple UI tests

On pull requests and merge groups, the Linux change detector compares the
commit under test to the event's base. The macOS and iOS simulator jobs run
for changes to either client, server files used by the shells, the Mac mini
profile, or their launcher, test commands, and workflows. The comparison
covers the entire merge group. Unrelated Python changes use Linux runners.
The same two Apple jobs run nightly on main at 18:37 UTC, including the
unsigned iOS archive and Mac mini install and uninstall verification.

## CodeQL

Swift analysis runs on changes to `clients/apple/` or its scan workflow and
weekly on Sunday at 18:43 UTC. Actions, JavaScript and TypeScript, and Python
scans run on Linux on pull requests, pushes to main, and the weekly schedule.

For the one-time switch from GitHub's managed CodeQL default setup, merge
the workflows with default setup still active. Then switch to advanced
setup in **Settings → Code security → CodeQL analysis** and set the
repository Actions variable `CODEQL_ADVANCED_UPLOAD` to `true`. Dispatch
`CodeQL` and `CodeQL Swift` on main to publish a baseline for every language.
Before the switch the workflows can analyze changes locally on the runners
while the managed setup continues publishing. GitHub blocks advanced
workflow uploads when default setup is active.
[Switching to advanced setup](https://docs.github.com/en/code-security/how-tos/find-and-fix-code-vulnerabilities/configure-code-scanning/configuring-advanced-setup-for-code-scanning)
