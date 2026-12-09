# Tool calls through the pipeline

Every `CallTool`, whatever brain emitted it, passes the kernel's pipeline before any I/O. An unknown tool name or invalid arguments return `invalid_args` and never reach the tool. Tool failures keep their kind, a non-JSON result becomes `permanent`, and the third `invalid_args` strike for one tool becomes `permanent` (K5, K7, C4, inv 11, U14, U17).

## Sub-features

- `tools-ok` runs a valid read tool and returns its JSON value, with a 64-char idempotency key in the tool's context.
- `tools-unknown` turns a tool name the agent wasn't given into `invalid_args`, never reaching the tool layer.
- `tools-invalid-args` turns arguments that fail the JSON Schema into `invalid_args`, never reaching the tool layer.
- `tools-failure-kind` passes a `ToolFailure("permanent", ...)` from the tool through as `permanent`.
- `tools-non-json` turns a non-JSON tool result into `permanent` "non-JSON result".
- `tools-order` joins results in listed order.
- `tools-strikes` makes the third consecutive `invalid_args` for one tool `permanent`.

## How to get to it (user POV)

- A brain returns `CallTool` effects for tools in its `tools` list. The host is built with `validator=JsonSchemaValidator()` and a `ToolPort`.

## Driving it with verify.py

Preconditions:

- `$V doctor` shows `JsonSchemaValidator: implemented` (ticket #3).

- **Mixed batch.** Run `$V drive tools --variant mixed`. One batch has a valid `lookup`, an unknown `drop_table`, a `lookup` with `q: 5`, a failing `broken` and a non-JSON `blob`. Expect `PASS tools.mixed`. The verdict shows `tool:0.0` value `{"q": "signups", "rows": 3}`, `tool:0.1` and `tool:0.2` `invalid_args`, and `tool:0.3` and `tool:0.4` `permanent`.
- **What reached the tools.** In the same run, `scratch/tool-calls.jsonl` lists only `lookup`, `broken`, `blob`, each with `key_len: 64`.
- **Strikes.** Run `$V drive tools --variant strikes`. Three turns each call `lookup` with `q: 5`. Expect `PASS tools.strikes` with kinds `invalid_args`, `invalid_args`, `permanent`, and an empty `tool-calls.jsonl`.
- **Proof.** `$VERIFY_ROOT/<run-id>/evidence/tools.<variant>/verdict.json` and `scratch/tool-calls.jsonl`.

## Gotchas

- At 997250f both variants are `PENDING` (`ports/jsonschema.py:validate` is a stub). Ticket #3 implements it.
- Against #3's commit `a4f107d` (driven from a snapshot), `tools.mixed` passed and `tools.strikes` failed: the third strike still came back `invalid_args`. The journey asserts the spec (K5). Never relax it.
- Only read tools are driven. `write` / `irreversible` tools need the ledger (#4), and the plain host refuses them with `FailClosed` until then.
- Extensions (`check`, guardrails, approval, ledger) on the plain host raise `NotImplementedError` until #3 wires them in. Add a variant with an extension when it does.
