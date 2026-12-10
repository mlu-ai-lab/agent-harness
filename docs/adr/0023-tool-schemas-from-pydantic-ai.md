# 0023 · `@tool` schemas come from `pydantic_ai.Tool`, through the model adapter module

Status: proposed for Mi's review in the M1a spec PR, 2026-12-10 (M1a grilling)

- The `@tool` API from ADR 0018 stays as it is. Reason: agent code shouldn't change when the schema source does.
- `@tool` in `agents/tools.py` builds its schema with `pydantic_ai.Tool(fn).tool_def`. Reason: one upstream for schemas that providers accept (section 11, the bake-off).
- The `pydantic_ai` call lives in `ports.model.tool_schema`, and `agents/tools.py` calls it. Reason: invariant 1 and G2 allow `pydantic_ai` in exactly one module, and `ports/model.py` already imports it for the model port.
- A conformance test (P2) pins the schemas of sample tools. Reason: a Pydantic AI upgrade that changes a schema shape fails a test instead of silently changing what the model sees, and K9 records the change as a tool version change.
