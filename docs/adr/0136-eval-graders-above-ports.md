# 0136 · Eval graders live in the agent layer above ports

Status: accepted by the owner on #226, 2026-12-18.

- Put the code graders in `agents.evals.graders`, next to the judge and trial runner in the existing `agents` layer. Reason: the answer-schema grader can use the JSON Schema adapter and the import-linter contract continues to enforce independence between `features` and `ports`.
- Compile answer schemas in `ports/jsonschema.py` with in-memory reference resolution. Reason: a grader can validate any JSON answer and resolve local definitions without accessing the filesystem or network.
- Update the grader module path in PRD section 7 in the next spec batch. Reason: the owner approved the move on #226 while preserving the grading contract.

Open edges: none.
