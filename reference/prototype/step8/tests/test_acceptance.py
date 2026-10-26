"""Step 8 acceptance: fan-out + sub-agents + a skill + approval + irreversible action + AG-UI events,
with real process kills.

Every step runs `python -m step8.acceptance` in a NEW process; CRASH_AT makes it os._exit(9) at an
exact point. Nothing survives a kill except the SQLite files (checkpoints, ledger, approvals,
skills, event outbox, the fake campaign service). Run: python -m step8.tests.test_acceptance
"""
import collections
import json
import os
import sqlite3
import subprocess
import sys
import tempfile

from step8.impl.world import World
from step8.tests.stream_checks import check_stream
from step8.tests.test_core import BASELINE

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def proc(folder, mode, crash=None, thread="investigation-1"):
    env = {k: v for k, v in os.environ.items() if k != "CRASH_AT"}
    if crash:
        env["CRASH_AT"] = crash
    p = subprocess.run([sys.executable, "-m", "step8.acceptance", folder, mode, thread], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=120)
    if p.returncode not in (0, 9):
        raise RuntimeError(p.stderr[-2000:])
    out = json.loads(p.stdout.strip().splitlines()[-1]) if p.returncode == 0 else None
    return p.returncode, out


def counts(world):
    return collections.Counter(e for e in world.executions() if not e.startswith("---"))


def events(folder):
    db = sqlite3.connect(os.path.join(folder, "events.db"))
    return [json.loads(r[0]) for r in db.execute("select event from events order by seq")]


def check(cond, msg, report):
    report.append(("PASS" if cond else "FAIL", msg))


def scenario_no_crash(report):
    with tempfile.TemporaryDirectory() as d:
        proc(d, "init")
        _, s = proc(d, "start")
        check(s["interrupts"][0]["tool"] == "pause_campaign", "run pauses for approval of pause_campaign", report)
        _, s = proc(d, "approve")
        w = World(d)
        check(s["done"] and s["result"] == BASELINE,
              "baseline result: skill v1 used, untrusted copy ignored, joined in listed order", report)
        check(all(n == 1 for n in counts(w).values()), "baseline: every model call and tool ran exactly once", report)
        by = check_stream(events(d), expect_runs_finished=2)
        it = next(e for e in by["RUN_FINISHED"] if e["outcome"]["type"] == "interrupt")["outcome"]["interrupts"][0]
        check(it["toolCallId"] == "agent:c_fx/p1" and it["subagentRunId"] == "/agent:c_fx"
              and len(it["metadata"]["args_hash"]) == 16,
              "AG-UI: pause surfaces as RUN_FINISHED interrupt tied to the sub-agent's tool call and args hash", report)
        check(any(e["outcome"]["type"] == "suspended" for e in by["SUBAGENT_FINISHED"]),
              "AG-UI: the waiting sub-agent reports SUBAGENT_FINISHED outcome=suspended", report)
        return counts(w)


def scenario_crashes(report, baseline):
    with tempfile.TemporaryDirectory() as d:
        w = World(d)
        proc(d, "init")
        code, _ = proc(d, "start", crash="analyst.query2")
        check(code == 9, "kill #1: inside analyst's 2nd query while siblings run", report)

        code, s = proc(d, "resume")
        c = counts(w)
        check(s["interrupts"] and s["interrupts"][0]["approval_id"] == "ask:p1:0", "resume reaches the fixer's approval", report)
        done_before = ["llm /llm:0", "tool data_quality", "tool skills_snapshot", "tool read_skill:funnel-decomposition",
                       "llm /agent:c_an/llm:0", "llm /agent:c_an/llm:1", "llm /agent:c_an/llm:2",
                       "tool query_metrics:channel", "llm /agent:c_fx/llm:0"]
        check(all(c[k] == 1 for k in done_before),
              "finished work not re-run (incl. the skill snapshot and skill read)", report)
        check(c["tool query_metrics:country"] == 2, "the step in flight at the kill ran again (at-least-once)", report)

        code, s = proc(d, "approve-tampered")
        check(not w.side_effects() and s["interrupts"][0]["approval_id"] == "ask:p1:1",
              "approval for different args is stale: nothing executed, asked again", report)

        code, _ = proc(d, "approve", crash="fixer.after_commit")
        check(code == 9 and len(w.side_effects()) == 1, "kill #2: after the campaign service committed", report)

        code, s = proc(d, "resume")
        c = counts(w)
        check(s["done"] and s["result"] == BASELINE, "final result identical to the no-crash run", report)
        check(len(w.side_effects()) == 1 and w.service_calls() == 2, "irreversible action happened once", report)
        check(all(c[k] == 1 for k in baseline if k.startswith("llm")), "no model call ran twice", report)
        check_stream(events(d), expect_runs_finished=3, expect_dangling_runs=2)
        check(True, "AG-UI stream after 2 kills: valid, complete, one result per tool call, 2 dangling runs", report)


def scenario_crash_after_model(report, baseline):
    with tempfile.TemporaryDirectory() as d:
        w = World(d)
        proc(d, "init")
        code, _ = proc(d, "start", crash="after_llm:/llm:0")
        check(code == 9, "kill #3: right after the orchestrator's model call returned", report)
        proc(d, "resume")
        _, s = proc(d, "approve")
        extra = counts(w) - baseline
        check(s["done"] and s["result"] == BASELINE, "result identical after a kill after a model response", report)
        check(extra == collections.Counter({"llm /llm:0": 1, "CRASH@after_llm:/llm:0": 1}),
              "only the in-flight model call repeated", report)


def scenario_skill_edited_mid_run(report):
    with tempfile.TemporaryDirectory() as d:
        w = World(d)
        proc(d, "init")
        code, _ = proc(d, "start", crash="after_llm:/agent:c_an/llm:0")   # analyst chose to read its skill
        proc(d, "edit-skill")                                             # skill changed to v2 on disk
        proc(d, "resume")
        _, s = proc(d, "approve")
        c = counts(w)
        check(code == 9 and s["done"] and "Method v1" in s["result"] and c["tool read_skill:funnel-decomposition"] == 1,
              "kill #4 + skill edited on disk: the paused run still read the v1 it started with", report)
        _, s1 = proc(d, "start", thread="investigation-2")
        check(bool(s1["interrupts"]) and len(w.side_effects()) == 1,
              "a second run asks for its own approval (an earlier run's approval is never reused)", report)
        _, s2 = proc(d, "approve", thread="investigation-2")
        check("Method v2" in s2["result"], "a new run picks up v2", report)


def scenario_crash_after_events(report, baseline):
    with tempfile.TemporaryDirectory() as d:
        w = World(d)
        proc(d, "init")
        code, _ = proc(d, "start", crash="after_emit:/agent:c_an/llm:1")    # events written, result not saved
        proc(d, "resume")
        _, s = proc(d, "approve")
        c = counts(w)
        by = check_stream(events(d), expect_runs_finished=2, expect_dangling_runs=1)
        q1 = [e for e in by["TOOL_CALL_START"] if e["toolCallId"] == "agent:c_an/q1"]
        check(code == 9 and c["llm /agent:c_an/llm:1"] == 2 and len(q1) == 1 and s["result"] == BASELINE,
              "kill #5 after events were sent: step re-ran, the UI saw its events once (outbox keys)", report)


if __name__ == "__main__":
    report = []
    base = scenario_no_crash(report)
    scenario_crashes(report, base)
    scenario_crash_after_model(report, base)
    scenario_skill_edited_mid_run(report)
    scenario_crash_after_events(report, base)
    for status, msg in report:
        print(f"{status:5} {msg}")
    failed = sum(s == "FAIL" for s, _ in report)
    print(f"\n{sum(s == 'PASS' for s, _ in report)}/{len(report)} passed")
    raise SystemExit(failed)
