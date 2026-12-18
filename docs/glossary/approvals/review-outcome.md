**Review outcome**:
What checking a decision against its request gives: approved, denied, or stale (the decision saw other arguments). Only an approved call runs. A denial reaches the model as a tool error. A stale decision means the human is asked again.
_Avoid_: verdict (the pipeline's `Allow`, `Block` or `NeedsApproval` for a call)
