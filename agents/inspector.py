"""The run inspector (S8, #51, ADR 0088, ADR 0122): a thread's runs as a timeline.

`inspect_thread(stores, thread_id)` reads, and never writes, the stores of one
database and returns the JSON `just inspect --json` prints and
`GET /threads/{thread_id}/inspect` returns (ADR 0099):

- the thread's runs, oldest first, and each one's status, from the outbox, as
  the run API lists them (ADR 0100);
- each run's agent and run context from its recording (E2);
- its steps, tool calls, model usage and lost-call charges (K11), questions and
  who answered them when, version stamps and trace id from the timeline the
  `TimelineObserver` noted (contract/timeline.py);
- each write's ledger status, and every `unknown_outcome` side effect to
  reconcile, from the ledger, with the rule `LedgerExtension.side_effects`
  uses (K4);
- a fork's source from the fork log.

`render` is the terminal form of the same JSON.
"""

import json
from collections.abc import Iterable
from typing import Any

from pydantic import JsonValue

from contract.events import is_client_execution, is_paused
from contract.ledger import LedgerIndex, LedgerRecord
from contract.outbox import Outbox, StoredEvent
from contract.timeline import Fact
from kernel.effects import Usage
from kernel.ids import RunScope
from runtimes.wiring import Backend

type Report = dict[str, JsonValue]


def inspect_thread(
    stores: Backend, thread_id: str, *, tenant_id: str | None = None
) -> Report:
    """The thread's timeline; only rows of `tenant_id` when given (S3)."""
    events = Outbox(stores.outbox).thread(thread_id, tenant_id=tenant_id)
    facts = stores.timeline.facts(thread_id, tenant_id=tenant_id)
    last: dict[str, StoredEvent] = {}
    for stored in events:
        if not is_client_execution(stored.event):
            last[stored.run_id] = stored
    runs = list(dict.fromkeys([*last, *(fact.run_id for fact in facts)]))
    by_run: dict[str, list[Fact]] = {run_id: [] for run_id in runs}
    for fact in facts:
        by_run[fact.run_id].append(fact)
    return {
        "thread_id": thread_id,
        "runs": [
            _run(stores, thread_id, run_id, last.get(run_id), by_run[run_id])
            for run_id in runs
        ],
    }


def _run(
    stores: Backend,
    thread_id: str,
    run_id: str,
    last: StoredEvent | None,
    facts: list[Fact],
) -> Report:
    started = stores.recordings.started(run_id)
    at: dict[tuple[str, str], dict[str, Any]] = {}
    for fact in facts:
        at[(json.dumps(fact.path), fact.kind)] = fact.fact
    ledger = _ledger(stores, thread_id, run_id)
    steps: list[JsonValue] = []
    tool_calls: list[JsonValue] = []
    usage, lost = Usage(), Usage()
    stamps: list[JsonValue] = []
    approvals: list[JsonValue] = []
    questions: list[JsonValue] = []
    trace_id: str | None = None
    for fact in facts:
        key = json.dumps(fact.path)
        path: list[JsonValue] = list(fact.path)
        if fact.kind == "started":
            begun, ended = fact.fact, at.get((key, "finished"))
            steps.append(_step(path, begun, ended))
            if begun.get("kind") == "tool":
                tool_calls.append(
                    {
                        "path": path,
                        "tool": begun.get("tool"),
                        "args_hash": begun.get("args_hash"),
                        "ledger": ledger.get(fact.path, (None,))[0],
                    }
                )
            if begun.get("kind") == "llm" and ended is not None:
                usage += Usage.model_validate(ended.get("usage") or {})
                lost += Usage.model_validate(ended.get("lost") or {})
        elif fact.kind == "agent":
            stamps.append({"path": path, "stamp": fact.fact.get("stamp")})
            if trace_id is None or not fact.path:
                trace_id = str(fact.fact.get("trace_id"))
        elif fact.kind == "asked" and fact.fact.get("question"):
            questions.append(_question(fact.fact, at.get((key, "answered"))))
        elif fact.kind == "asked":
            approvals.append(_approval(fact.fact, at.get((key, "answered"))))
    source = stores.forks.source(run_id)
    return {
        "run_id": run_id,
        "agent": started.agent if started is not None else _root_agent(stamps),
        "status": _status(last),
        "context": None if started is None else started.context.model_dump(mode="json"),
        "trace_id": trace_id,
        "forked_from": None if source is None else source.model_dump(mode="json"),
        "stamps": stamps,
        "steps": steps,
        "tool_calls": tool_calls,
        "costs": {
            "usage": usage.model_dump(mode="json"),
            "lost_calls": lost.model_dump(mode="json"),
        },
        "approvals": approvals,
        "questions": questions,
        "unknown_outcomes": [
            {"path": list(path), "tool": tool}
            for path, (status, tool) in ledger.items()
            if status == "unknown_outcome"
        ],
    }


def _step(
    path: list[JsonValue], begun: dict[str, Any], ended: dict[str, Any] | None
) -> Report:
    """One step: still `started` until it finished; attempts as last counted."""
    attempts = begun.get("attempt", 1)
    duration = None
    status = "started"
    if ended is not None:
        status = ended.get("status") or "ok"
        attempts = max(attempts, ended.get("attempt", 1))
        if ended.get("attempt") == begun.get("attempt"):
            duration = round(ended["at"] - begun["at"], 6)
    return {
        "path": path,
        "kind": begun.get("kind"),
        "status": status,
        "attempts": attempts,
        "duration_s": duration,
    }


def _approval(asked: dict[str, Any], answered: dict[str, Any] | None) -> Report:
    """A question and its answer; None fields while it is open or went stale."""
    answer = answered or {}
    return {
        "id": asked.get("id"),
        "tool": asked.get("tool"),
        "args_hash": asked.get("args_hash"),
        "approved": answer.get("approved"),
        "approver": answer.get("approver"),
        "requested_at": asked.get("at"),
        "decided_at": answer.get("at"),
    }


def _question(asked: dict[str, Any], answered: dict[str, Any] | None) -> Report:
    """A question (F9) and its answer: the option id or free text, who, when."""
    answer = answered or {}
    return {
        "id": asked.get("id"),
        "text": asked.get("text"),
        "answer": answer.get("answer"),
        "answerer": answer.get("answerer"),
        "requested_at": asked.get("at"),
        "answered_at": answer.get("at"),
    }


def _ledger(
    stores: Backend, thread_id: str, run_id: str
) -> dict[tuple[str, ...], tuple[str, str]]:
    """Each write's ledger status and tool, by effect path."""
    index = stores.ledger
    if not isinstance(index, LedgerIndex):
        return {}
    scope = RunScope(thread_id=thread_id, run_id=run_id, path=())
    return {
        record.path: (_ledger_status(record), record.tool)
        for record in index.under(scope)
    }


def _ledger_status(record: LedgerRecord) -> str:
    """`done`, or `unknown_outcome` for a call that may have run (K4): still
    started, or a stored `permanent` error; `invalid_args` never ran."""
    result = record.entry.result
    if record.entry.status == "started":
        return "unknown_outcome"
    if result is None or result.error_kind is None:
        return "done"
    return "invalid_args" if result.error_kind == "invalid_args" else "unknown_outcome"


def _status(last: StoredEvent | None) -> str:
    """As the run API reads it (ADR 0100): paused, the result's status, or
    running when its last segment hasn't ended (still running, or killed)."""
    if last is None:
        return "unknown"
    event = last.event
    if event.get("type") != "RUN_FINISHED":
        return "running"
    if is_paused(event):
        return "paused"
    result = event.get("result")
    status = result.get("status") if isinstance(result, dict) else None
    return status if isinstance(status, str) else "done"


def _root_agent(stamps: Iterable[JsonValue]) -> str | None:
    for entry in stamps:
        if isinstance(entry, dict) and entry.get("path") == []:
            stamp = entry.get("stamp")
            agent = stamp.get("agent") if isinstance(stamp, dict) else None
            if isinstance(agent, str):
                return agent
    return None


def render(report: Report) -> str:
    """The report for a terminal: one block per run, a line per step."""
    lines = [f"thread {report['thread_id']}"]
    runs = report["runs"]
    assert isinstance(runs, list)
    for run in runs:
        assert isinstance(run, dict)
        lines.append("")
        lines.append(f"run {run['run_id']}  {run['agent']}  {run['status']}")
        context = run["context"] if isinstance(run["context"], dict) else {}
        lines.append(
            f"  for user {context.get('user_id')}, tenant {context.get('tenant_id')}"
            f"  trace {run['trace_id']}"
        )
        source = run["forked_from"]
        if isinstance(source, dict):
            lines.append(
                f"  forked from thread {source['thread_id']}, run {source['run_id']},"
                f" step {source['from_step']}"
            )
        for entry in _items(run["stamps"]):
            stamp = entry["stamp"] if isinstance(entry["stamp"], dict) else {}
            lines.append(
                f"  stamp /{_path(entry['path'])}: {stamp.get('agent')}"
                f" prompt {str(stamp.get('prompt_hash'))[:12]} model {stamp.get('model')}"
            )
        calls = {_path(c["path"]): c for c in _items(run["tool_calls"])}
        lines.append("  steps:")
        for step in _items(run["steps"]):
            where = _path(step["path"])
            call = calls.get(where)
            what = "" if call is None else f" {call['tool']} ledger {call['ledger']}"
            lines.append(
                f"    {where:<28} {step['kind']:<5} {step['status']:<16}"
                f" attempts {step['attempts']}{what}"
            )
        costs = run["costs"] if isinstance(run["costs"], dict) else {}
        lines.append(
            f"  usage {_usage(costs.get('usage'))}; lost calls"
            f" {_usage(costs.get('lost_calls'))}"
        )
        for approval in _items(run["approvals"]):
            answer = (
                "open"
                if approval["approved"] is None
                else f"{'approved' if approval['approved'] else 'denied'} by"
                f" {approval['approver']} at {approval['decided_at']}"
            )
            lines.append(
                f"  approval {approval['id']} {approval['tool']}: asked at"
                f" {approval['requested_at']}, {answer}"
            )
        for question in _items(run["questions"]):
            answer = (
                "open"
                if question["answerer"] is None
                else f"answered {question['answer']!r} by {question['answerer']}"
                f" at {question['answered_at']}"
            )
            lines.append(
                f"  question {question['id']} {question['text']!r}: asked at"
                f" {question['requested_at']}, {answer}"
            )
        for unknown in _items(run["unknown_outcomes"]):
            lines.append(
                f"  unknown_outcome /{_path(unknown['path'])} {unknown['tool']}:"
                " may have run; reconcile"
            )
    return "\n".join(lines)


def _items(value: JsonValue) -> list[dict[str, Any]]:
    listed = value if isinstance(value, list) else []
    return [item for item in listed if isinstance(item, dict)]


def _path(path: JsonValue) -> str:
    return "/".join(str(part) for part in path) if isinstance(path, list) else ""


def _usage(usage: JsonValue) -> str:
    if not isinstance(usage, dict):
        return "-"
    return (
        f"{usage.get('input')} in, {usage.get('output')} out,"
        f" ${usage.get('cost_usd') if usage.get('cost_usd') is not None else '?'}"
    )
