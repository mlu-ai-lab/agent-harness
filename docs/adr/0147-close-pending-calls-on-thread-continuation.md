# 0147 · Close pending calls on thread continuation

Status: proposed in the PR closing #198.

- When `ToolLoopBrain.continue_thread` inherits a transcript ending in an assistant message with tool calls, it appends an error result for each call in order before the new user message. Reason: providers require a result for every call, and the next run should keep the conversation and know the calls never ran.
- The continuation only changes the new run's transcript. Reason: the prior checkpoint and recording should still describe the run that stopped, and the same repair should work when continuing older checkpoints or replaying a continued run.
