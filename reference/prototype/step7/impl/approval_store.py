"""Durable approval inbox, owned by the host (not the brain, not the framework).

Why it exists (found by the crash test): LangGraph saves a resume value together with the step's
other pending writes. If the process dies right after the human answers, that write can be lost
and the run asks again. The run fails closed, which is safe, but the human would be asked twice.
So the host records every decision BEFORE resuming, and when a run asks again for the same tool
call with the same argument hash, the host answers from the record instead of the human.
"""
import json
import sqlite3
import time


class ApprovalStore:
    """Decisions are scoped to one thread and one tool call in one (sub-)agent: tool call ids come
    from the model and repeat across runs, so an approval given in one run must never answer
    another (found by the step 8 tests: a second run was auto-approved before this scoping)."""

    def __init__(self, path: str, thread_id: str, ttl_seconds: int = 3600):
        self.db, self.thread, self.ttl = sqlite3.connect(path, isolation_level=None), thread_id, ttl_seconds
        self.db.execute("create table if not exists decisions (scope text, args_hash text, "
                        "decision text, approver text, expires_at real)")

    def _scope(self, request: dict) -> str:
        return f'{self.thread}|{request.get("subagent_run_id") or ""}|{request["target_call_id"]}'

    def record(self, request: dict, decision: dict):
        self.db.execute("insert into decisions values (?,?,?,?,?)",
                        (self._scope(request), decision["args_hash"], json.dumps(decision),
                         decision.get("approver", "unknown"), time.time() + self.ttl))

    def match(self, request: dict):
        """A decision for this exact call, in this run, with these exact arguments, still valid."""
        row = self.db.execute("select decision from decisions where scope=? and args_hash=? "
                              "and expires_at>? order by rowid desc limit 1",
                              (self._scope(request), request["args_hash"], time.time())).fetchone()
        return json.loads(row[0]) if row else None
