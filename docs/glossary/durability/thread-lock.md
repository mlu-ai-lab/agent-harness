**Thread lock**:
What keeps a thread to one live execution at a time: a `flock` on SQLite, a session advisory lock on Postgres. Taking it gives a fence.
_Avoid_: lease (that is S7's timed claim on a run, M2), mutex
