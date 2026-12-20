# 0200 · Strip known secrets from the run recording

Owner decision, 2026-12-20 (#386). The recorder applies the existing secret detector to the run input, carried state, recorded effect arguments and outcomes, human answers and the finished result before saving copies. Reason: replay and exported records should not retain recognized credentials supplied to a run.

Replay compares the corresponding stripped requests for new recordings and serves the stripped outcomes and decisions without live calls. Older recordings keep their original hash format. Replay can diverge when a replacement changes the brain's decision or the validity of a subsequent call. Reason: preserve request checking without needing the removed text.

Trace content stays off by default. A deployment must approve a sensitive-input policy before opting in. The recorder change is prospective and separate from durable live-execution state.
