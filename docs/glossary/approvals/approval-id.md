**Approval id**:
The id of one approval request, and the key `Host.resume` reads answers by. For a gated tool call it is `<tool effect path>/ask:<n>`, with n starting at 0. A stale answer is asked again under n + 1. Unique in the run, across parallel sub-agents too.
_Avoid_: interrupt id (an interrupt is the AG-UI event that carries a request, and its `id` is the approval id)
