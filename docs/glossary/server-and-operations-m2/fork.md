**Fork**:
A new run on a new thread that reuses another run's first k steps (the root agent's turns up to k) and runs the rest live, on the current code. The original thread is unchanged.
_Avoid_: branch (that is F13's user-facing word), replay (a replay calls nothing live)
