# 0195 · Bind HTTP forks to the source principal

An authenticated HTTP fork must match both the tenant and user on the selected source run. Each runtime checks the saved context before reusing the selected run's data or starting live work. Reason: a fork keeps the source's credentials and user-scoped memory and must act only for that authenticated principal.

The operator-facing local fork continues to use the source context without an HTTP caller. The HTTP endpoint returns 404 when the selected run is outside the caller's principal.
