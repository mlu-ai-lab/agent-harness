# 0199 · Require the owning tenant's context on direct starts

Owner decision, 2026-12-20 (#391). Direct host starts and queued admission check an HTTP thread's stored owner against the new run's tenant before writing run state. Missing or different tenant IDs fail closed. Reason: stores tag run data with the HTTP thread's owner, so the execution context must match that visibility.

Unowned threads continue to support local starts. The ownership check does not claim a thread or replace its supplied context.
