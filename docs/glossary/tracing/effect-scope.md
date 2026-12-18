**Effect scope**:
The context an observer sets around one model or tool call (`EffectScopes.effect_scope`). The step enters it after `effect_started` and leaves it however the call ends; every observer's scope nests inside the one before.
