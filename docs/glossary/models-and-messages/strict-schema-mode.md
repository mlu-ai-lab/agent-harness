**Strict schema mode**:
A provider enforcing a tool's input schema on the model's arguments. `PydanticAIModel(strict=True)` asks for it by default, except for providers or models named in `HARNESS_STRICT_OFF`, where a provider's policy rejects it (ADR 0042). The brain validates answers either way.
_Avoid_: structured outputs (the provider's name for it)
