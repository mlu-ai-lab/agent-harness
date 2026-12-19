# 0168 · Repo Q&A checks citations before publishing answers

Implements #339.

- Load the example agent file for `just run repo_qa` from the checkout root, with a local agent file taking precedence. Reason: the shell can try the example directly and local projects retain their current agent lookup.
- Require structured claims with source ranges and check the ranges using the current run's completed reads. Reason: the brain can reject invented citations during live execution and replay without reading the repository again.
- Suppress model-step text and publish only the checked final answer. Reason: the event stream could otherwise expose a draft before its citations are checked.
- Apply the standard redaction, injection screen, prompt caching and K11 cap. Reason: the example uses the same execution policies as other harness agents.
