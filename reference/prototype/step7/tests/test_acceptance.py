"""Acceptance: fan-out + sub-agents + approval + irreversible action, with real process kills.

Every step runs `python -m step7.acceptance` in a NEW process; CRASH_AT makes it os._exit(9) at an
exact point. Nothing survives a kill except the SQLite files (checkpoints, ledger, approvals,
the fake campaign service). Run: python -m step7.tests.test_acceptance
"""
import collections
import json
import os
import subprocess
import sys
import tempfile

from step7.impl.world import World
from step7.tests.test_core import BASELINE

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def proc(folder, mode, crash=None):
    env = {**os.environ, **({"CRASH_AT": crash} if crash else {})}
    env.pop("CRASH_AT", None) if not crash else None
    p = subprocess.run([sys.executable, "-m", "step7.acceptance", folder, mode], cwd=ROOT, env=env,
                       capture_output=True, text=True, timeout=120)
    out = json.loads(p.stdout.strip().splitlines()[-1]) if p.returncode == 0 else None
    return p.returncode, out


def counts(world):
    return collections.Counter(e for e in world.executions() if not e.startswith("---"))


def check(cond, msg, report):
    report.append(("PASS" if cond else "FAIL", msg))


def scenario_no_crash(report):
    with tempfile.TemporaryDirectory() as d:
        _, s = proc(d, "start")
        check(s["interrupts"][0]["tool"] == "pause_campaign", "run pauses for approval of pause_campaign", report)
        _, s = proc(d, "approve")
        w = World(d)
        check(s["done"] and s["result"] == BASELINE, "baseline result, joined in listed order", report)
        check(all(n == 1 for n in counts(w).values()), "baseline: every model call and tool ran exactly once", report)
        return counts(w)


def scenario_crashes(report):
    with tempfile.TemporaryDirectory() as d:
        w = World(d)
        code, _ = proc(d, "start", crash="analyst.query2")
        check(code == 9, "kill #1: process killed inside analyst's 2nd query while siblings run", report)

        code, s = proc(d, "resume")
        c = counts(w)
        check(s["interrupts"] and s["interrupts"][0]["approval_id"] == "ask:p1:0", "resume reaches the fixer's approval", report)
        check(c["llm /llm:0"] == 1 and c["tool data_quality"] == 1 and c["llm /agent:c_an/llm:0"] == 1
              and c["llm /agent:c_an/llm:1"] == 1 and c["tool query_metrics:channel"] == 1
              and c["llm /agent:c_fx/llm:0"] == 1,
              "finished work not re-run: plan call, sibling tool, sibling sub-agent, analyst's 1st query", report)
        check(c["tool query_metrics:country"] == 2, "the step in flight at the kill ran again (at-least-once)", report)

        code, s = proc(d, "approve-tampered")
        check(not w.side_effects() and s["interrupts"][0]["approval_id"] == "ask:p1:1",
              "approval for different args is stale: nothing executed, asked again", report)

        code, _ = proc(d, "approve", crash="fixer.after_commit")
        check(code == 9 and len(w.side_effects()) == 1,
              "kill #2: after the campaign service committed, before the result was saved", report)

        code, s = proc(d, "resume")
        c = counts(w)
        check(s["done"] and s["result"] == BASELINE, "final result identical to the no-crash run", report)
        check(len(w.side_effects()) == 1 and w.service_calls() == 2,
              "irreversible action happened once (service called twice, deduped by idempotency key)", report)
        check(c["ledger-retry-same-key pause_campaign"] == 1, "ledger saw the in-flight call and retried with the same key", report)
        check(all(c[f"llm {x}"] == 1 for x in ["/llm:0", "/llm:1", "/agent:c_an/llm:2", "/agent:c_fx/llm:1"]),
              "no model call ran twice", report)
        reused = c["host: approval reused from store"]
        report.append(("NOTE", f"approval lost by the kill and answered from the host's store: {reused} time(s)"))


def scenario_crash_after_model(report):
    with tempfile.TemporaryDirectory() as d:
        w = World(d)
        code, _ = proc(d, "start", crash="after_llm:/llm:0")
        check(code == 9, "kill #3: right after the orchestrator's model call returned", report)
        proc(d, "resume")
        _, s = proc(d, "approve")
        c = counts(w)
        check(s["done"] and s["result"] == BASELINE, "result identical after a kill after a model response", report)
        check(c["llm /llm:0"] == 2 and sum(c.values()) - c["llm /llm:0"] - c["CRASH@after_llm:/llm:0"] == 10,
              "only the in-flight model call repeated (an unsaved answer is paid for twice)", report)


if __name__ == "__main__":
    report = []
    scenario_no_crash(report)
    scenario_crashes(report)
    scenario_crash_after_model(report)
    for status, msg in report:
        print(f"{status:5} {msg}")
    failed = sum(s == "FAIL" for s, _ in report)
    print(f"\n{sum(s == 'PASS' for s, _ in report)}/{sum(s != 'NOTE' for s, _ in report)} passed")
    raise SystemExit(failed)
