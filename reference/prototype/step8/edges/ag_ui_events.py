"""AG-UI 1.0 events from our effect lifecycle. The ONLY step-8 file that imports ag_ui.

Runtimes call the sink when work actually happens (inside durable steps), so a replay that reuses
a saved result emits nothing. Events go to an outbox table with a unique key; a step that re-runs
after a crash produces the same keys, so the stream a UI tails stays exactly-once per key.

Mapping (our concept -> AG-UI 1.0):
  model call          TEXT_MESSAGE_START/CONTENT/END, TOOL_CALL_START/ARGS/END per requested call
  tool call result    TOOL_CALL_RESULT
  RunAgent            SUBAGENT_STARTED (parent_tool_call_id = the delegate call),
                      SUBAGENT_FINISHED success | suspended (interrupt ids)
  approval request    RUN_FINISHED outcome=interrupt, Interrupt(tool_call_id, expires_at, args hash)
  approval decision   ResumeEntry(interrupt_id, status, payload) -> our Decision
  skills snapshot     CUSTOM "skills_loaded"
"""
import json
import sqlite3

from ag_ui._generated.models import (Interrupt, ResumeEntry, RunFinishedInterruptOutcome,
                                     RunFinishedSuccessOutcome, SubagentFinishedSuccessOutcome,
                                     SubagentFinishedSuspendedOutcome)
from ag_ui.core import (CustomEvent, RunFinishedEvent, RunStartedEvent, SubagentFinishedEvent,
                        SubagentStartedEvent, TextMessageContentEvent, TextMessageEndEvent,
                        TextMessageStartEvent, ToolCallArgsEvent, ToolCallEndEvent, ToolCallResultEvent,
                        ToolCallStartEvent)


def sub_id(path):
    return "/" + "/".join(path) if path else None


def qualified(path, call_id):
    """Tool call ids from the model are only unique within one agent; qualify them."""
    return "/".join([*path, call_id])


class AgUiOutbox:
    def __init__(self, db_path: str, thread_id: str, run_id: str):
        self.thread_id, self.run_id = thread_id, run_id
        self.db = sqlite3.connect(db_path, isolation_level=None)
        self.db.execute("create table if not exists events (seq integer primary key autoincrement, "
                        "key text unique, run_id text, event text)")

    def _emit(self, key, event):
        self.db.execute("insert or ignore into events (key, run_id, event) values (?,?,?)",
                        (key, self.run_id, event.model_dump_json(by_alias=True, exclude_none=True)))

    def events(self):
        return [json.loads(r[0]) for r in self.db.execute("select event from events order by seq")]

    # ---- called by runtimes, inside durable steps --------------------------------------------
    def llm_done(self, path, effect, result):
        sid, mid = sub_id(path), "/".join(["", *path, effect.effect_id])
        msg = result.message
        if msg.content:
            self._emit(f"text:{mid}:start", TextMessageStartEvent(message_id=mid, role="assistant", subagent_run_id=sid))
            self._emit(f"text:{mid}:content", TextMessageContentEvent(message_id=mid, delta=msg.content, subagent_run_id=sid))
            self._emit(f"text:{mid}:end", TextMessageEndEvent(message_id=mid, subagent_run_id=sid))
        for c in msg.tool_calls:
            tid = qualified(path, c.id)
            self._emit(f"call:{tid}:start", ToolCallStartEvent(tool_call_id=tid, tool_call_name=c.name,
                                                                parent_message_id=mid, subagent_run_id=sid))
            self._emit(f"call:{tid}:args", ToolCallArgsEvent(tool_call_id=tid, delta=json.dumps(c.args), subagent_run_id=sid))
            self._emit(f"call:{tid}:end", ToolCallEndEvent(tool_call_id=tid, subagent_run_id=sid))

    def tool_done(self, path, effect, result):
        sid = sub_id(path)
        if effect.effect_id == "skills:snapshot":
            value = [{"name": s["name"], "sha": s["sha"]} for s in result.value] if result.status == "ok" else result.error
            self._emit(f"skills:{sid}", CustomEvent(name="skills_loaded", value=value, subagent_run_id=sid))
            return
        tid = qualified(path, effect.call.id)
        content = str(result.value) if result.status == "ok" else f"ERROR [{result.error_kind}]: {result.error}"
        self._emit(f"call:{tid}:result", ToolCallResultEvent(message_id=f"{tid}:result", tool_call_id=tid,
                                                             content=content, role="tool", subagent_run_id=sid))

    def agent_started(self, path, effect):
        child = sub_id([*path, effect.effect_id])
        self._emit(f"sub:{child}:started:{self.run_id}", SubagentStartedEvent(
            subagent_run_id=child, name=effect.agent, description=effect.task, parent_subagent_run_id=sub_id(path),
            parent_tool_call_id=qualified(path, effect.effect_id.removeprefix("agent:"))))

    def agent_suspended(self, path, effect, interrupt_ids):
        child = sub_id([*path, effect.effect_id])
        self._emit(f"sub:{child}:suspended:{self.run_id}", SubagentFinishedEvent(
            subagent_run_id=child, outcome=SubagentFinishedSuspendedOutcome(interrupt_ids=interrupt_ids)))

    def agent_finished(self, path, effect, answer):
        child = sub_id([*path, effect.effect_id])
        self._emit(f"sub:{child}:finished", SubagentFinishedEvent(
            subagent_run_id=child, result=answer, outcome=SubagentFinishedSuccessOutcome()))
        tid = qualified(path, effect.effect_id.removeprefix("agent:"))
        self._emit(f"call:{tid}:result", ToolCallResultEvent(message_id=f"{tid}:result", tool_call_id=tid,
                                                             content=str(answer), role="tool", subagent_run_id=sub_id(path)))

    # ---- called by the host, once per process run ----------------------------------------------
    def run_started(self):
        self._emit(f"run:{self.run_id}:started", RunStartedEvent(thread_id=self.thread_id, run_id=self.run_id))

    def run_finished(self, result=None, approval_requests=()):
        if approval_requests:
            outcome = RunFinishedInterruptOutcome(interrupts=[to_interrupt(r) for r in approval_requests])
        else:
            outcome = RunFinishedSuccessOutcome()
        self._emit(f"run:{self.run_id}:finished", RunFinishedEvent(thread_id=self.thread_id, run_id=self.run_id,
                                                                   result=result, outcome=outcome))


def interrupt_id(request: dict) -> str:
    return f'{request.get("subagent_run_id") or ""}/{request["approval_id"]}'


def to_interrupt(request: dict) -> Interrupt:
    path = (request.get("subagent_run_id") or "").strip("/").split("/") if request.get("subagent_run_id") else []
    return Interrupt(id=interrupt_id(request), reason="tool_approval", message=request.get("reason"),
                     tool_call_id=qualified(path, request["target_call_id"]), expires_at=request.get("expires_at"),
                     subagent_run_id=request.get("subagent_run_id"),
                     metadata={"tool": request["tool"], "args": request["args"], "args_hash": request["args_hash"]})


def decision_from_resume(entry: dict, request: dict, approver: str) -> dict:
    """A UI answers with an AG-UI ResumeEntry; the host turns it into our Decision."""
    e = ResumeEntry.model_validate(entry)
    assert e.interrupt_id == interrupt_id(request), "resume entry answers a different interrupt"
    payload = e.payload or {}
    return {"approved": e.status == "resolved" and bool(payload.get("approved")),
            "args_hash": payload.get("args_hash", ""), "approver": approver, "message": payload.get("message")}
