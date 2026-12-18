**Attempt**:
One physical execution of a durable step, counted from 1 for each run scope. A step bumps its counter as its first action, so a step that runs again after a crash or a retry gets the next number. Recordings and trace spans are keyed by it.
_Avoid_: retry (only attempts after the first are retries), try
