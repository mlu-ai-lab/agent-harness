# 0034 · `@tool` checks arguments with the schema Pydantic AI built

Status: proposed for Mi's review in the #45 PR, 2026-12-10

ADR 0023 moved `@tool`'s schema to `pydantic_ai.Tool(fn).tool_def`. Pydantic AI's schema is not always the shape `@tool`'s own pydantic model accepted: for a function whose only parameter is a model, it sends that model's schema itself (`{"street": ..., "city": ...}`), not `{"address": {...}}`. A tool checked by the old model would reject every call the model makes from the new schema.

- `ports.model.tool_args(fn, *, name)` returns Pydantic AI's validator for the same function schema: it takes a call's arguments and returns the function's keyword arguments, defaults filled, the `ToolContext` parameter left out. `FunctionTool.invoke` uses it, and `@tool` no longer builds a `create_model` model. Reason: the schema the model sees and the check its arguments pass come from one source, so they can't disagree, today or after an upgrade.
- `tool_schema` and `tool_args` both build the `Tool` from the function as Pydantic AI should see it: the same name, docstring and module, its signature without the `ToolContext` parameter. Reason: Pydantic AI recognises only its own `RunContext`, and `@tool` allows `ToolContext` in any position (ADR 0018).
- `@tool` keeps its own checks before calling the adapter: a reserved name, a missing docstring, an untyped or positional-only parameter raise `ValueError` as before. Reason: the ADR 0018 errors stay what agent code sees.
- An invalid call still raises `ToolFailure("invalid_args", nothing_sent=True)`; Pydantic AI's validator raises pydantic's `ValidationError`, which `invoke` converts as before.
- Every existing `@tool` schema loses pydantic's `title` keys, and a lone model parameter's schema unwraps. K9 records either as a tool version change; no production run exists yet (ADR 0018, "P2").
- `tool_args` widens `ports/model.py`'s section 7 surface by one function, so Mi confirms it, and the next spec PR lists it there.
