#!/usr/bin/env python3
"""Drive the agent harness for real and keep the evidence. Stdlib only.

    verify.py doctor
    verify.py list
    verify.py drive <journey|all> [--variant V] [--runtime langgraph|plain]
                    [--crash LABEL [--crash-step start|approve]] [--run-id ID]
    verify.py cleanup <run-id>

Every step runs in its own fresh process (uv run --no-sync python ...) from the repo
root. Scratch state goes to $VERIFY_ROOT/<run-id>/scratch/, proof to
$VERIFY_ROOT/<run-id>/evidence/ (VERIFY_ROOT defaults to /tmp/verify-agent-harness).
Exit codes: 0 pass, 1 fail, 2 pending (a public component is still a T0 stub), 3 usage.
"""

import argparse
import ast
import hashlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
ROOT = SKILL.parents[2]
DRIVE = SKILL / "scripts" / "drive.py"
VERIFY_ROOT = Path(os.environ.get("VERIFY_ROOT", "/tmp/verify-agent-harness"))
STEP_TIMEOUT_S = 120
PASS, FAIL, PENDING = "pass", "fail", "pending"
THREAD = "verify"  # drive.py's thread id
EXIT = {PASS: 0, FAIL: 1, PENDING: 2}


def scenario_answer():
    """ANSWER from tests/scenario.py, read without importing the harness."""
    tree = ast.parse((ROOT / "tests" / "scenario.py").read_text())
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and getattr(node.targets[0], "id", "") == "ANSWER"
        ):
            return ast.literal_eval(node.value)
    raise SystemExit("ANSWER not found in tests/scenario.py")


def git(*args):
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True
    ).stdout.strip()


def run_child(argv, env_extra=None):
    """Start a fresh process group; on timeout kill exactly that group, nothing else."""
    env = {k: v for k, v in os.environ.items() if k != "CRASH_AT"}
    env["PYTHONPATH"] = str(ROOT)
    env.update(env_extra or {})
    started = time.time()
    proc = subprocess.Popen(
        argv,
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=STEP_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out, err = proc.communicate()
        err += f"\n[verify] killed after {STEP_TIMEOUT_S}s"
    return proc.returncode, out, err, round(time.time() - started, 3)


class Run:
    """One variant's steps and checks; writes evidence as it goes."""

    def __init__(self, run_id, name):
        self.name = name
        self.scratch = VERIFY_ROOT / run_id / "scratch" / name
        self.evidence = VERIFY_ROOT / run_id / "evidence" / name
        self.scratch.mkdir(parents=True, exist_ok=True)
        self.evidence.mkdir(parents=True, exist_ok=True)
        self.steps, self.checks, self.stub = 0, [], None

    def step(self, label, argv, env_extra=None):
        code, out, err, seconds = run_child(argv, env_extra)
        lines = out.strip().splitlines()
        try:
            result = json.loads(lines[-1]) if lines else None
        except json.JSONDecodeError:
            result = None
        if isinstance(result, dict) and result.get("stub"):
            where = result.get("message") or "a T0 stub; `verify.py doctor` lists which"
            self.stub = self.stub or f"{label}: NotImplementedError in {where}"
        record = {
            "step": label,
            "argv": argv,
            "env": env_extra or {},
            "cwd": str(ROOT),
            "exit_code": code,
            "seconds": seconds,
            "result": result,
            "stdout": out,
            "stderr": err,
        }
        self.steps += 1
        path = self.evidence / f"step-{self.steps:02d}-{label}.json"
        path.write_text(json.dumps(record, indent=2))
        return code, result

    def check(self, label, ok, detail=None):
        self.checks.append({"check": label, "ok": bool(ok), "detail": detail})
        return bool(ok)

    def finish(self, extra=None):
        snapshot_scratch(self.scratch, self.evidence / "scratch")
        failed = [c for c in self.checks if not c["ok"]]
        outcome = (
            PENDING if self.stub else (FAIL if failed or not self.checks else PASS)
        )
        verdict = {
            "variant": self.name,
            "outcome": outcome,
            "pending_reason": self.stub,
            "checks": self.checks,
            "git_head": git("rev-parse", "HEAD"),
            "git_dirty": bool(git("status", "--porcelain")),
            **(extra or {}),
        }
        (self.evidence / "verdict.json").write_text(json.dumps(verdict, indent=2))
        return verdict


def snapshot_scratch(scratch, target):
    """Copy text artifacts; dump every SQLite file as JSON so side effects survive cleanup."""
    target.mkdir(parents=True, exist_ok=True)
    for path in sorted(scratch.rglob("*")):
        if not path.is_file() or path.suffix in (".sqlite-wal", ".sqlite-shm"):
            continue
        rel = path.relative_to(scratch)
        out = target / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix == ".sqlite":
            out.with_suffix(".sqlite.json").write_text(
                json.dumps(dump_sqlite(path), indent=2)
            )
        else:
            shutil.copy2(path, out)


def dump_sqlite(path):
    def cell(value):
        return f"<{len(value)} bytes>" if isinstance(value, bytes) else value

    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        tables = [
            r[0]
            for r in db.execute("select name from sqlite_master where type='table'")
        ]
        return {
            t: [[cell(v) for v in row] for row in db.execute(f'select * from "{t}"')]
            for t in tables
        }


def py(*args):
    return ["uv", "run", "--no-sync", "python", *args]


# ---- journeys: each returns a list of verdicts --------------------------------


def simple(journey, check):
    """A journey whose variants are one drive.py process each."""

    def run(run_id, variant, opts):
        r = Run(run_id, f"{journey}.{variant}")
        code, result = r.step(variant, py(str(DRIVE), journey, variant, str(r.scratch)))
        if (
            r.check("exit code 0", code == 0, code)
            and not r.stub
            and result is not None
        ):
            check(variant, r, result)
        return r.finish()

    return run


def check_loop(variant, r, res):
    s = res["status"]["result"]
    if variant == "done":
        r.check("status done", s["status"] == "done", s)
        r.check(
            "answer is both model turns",
            s["answer"] == ["first", "second"],
            s["answer"],
        )
        r.check("2 steps", s["steps"] == 2, s["steps"])
        r.check(
            "model called at llm:0 then llm:1",
            res["model_paths"] == [["llm:0"], ["llm:1"]],
            res["model_paths"],
        )
        r.check(
            "each model call ran once",
            res["executions"] == {"llm /llm:0": 1, "llm /llm:1": 1},
            res["executions"],
        )
    elif variant == "budget":
        r.check(
            "status stopped at max_steps=1",
            s["status"] == "stopped" and s["steps"] == 1,
            s,
        )
        r.check(
            "second model call never made",
            res["model_paths"] == [["llm:0"]],
            res["model_paths"],
        )
    elif variant == "model-failure":
        r.check("status failed", s["status"] == "failed", s)
        r.check(
            "error carries provider message", s["error"] == "provider down", s["error"]
        )
        r.check(
            "no kernel retry", res["executions"] == {"llm /llm:0": 1}, res["executions"]
        )


def check_human(variant, r, res):
    s = res["status"]["result"]
    approved = variant == "approve"
    r.check("status done", s["status"] == "done", s)
    r.check(
        f"decision approved={approved}",
        s["answer"]["approved"] is approved,
        s["answer"],
    )
    r.check(
        "human asked once by approval id", res["asked"] == ["approval-1"], res["asked"]
    )
    r.check("plain host refuses resume", "never pauses" in res["resume"], res["resume"])


def check_tools(variant, r, res):
    s = res["status"]["result"]
    reached = res["reached_tool_layer"]
    r.check("status done", s["status"] == "done", s)
    if variant == "strikes":
        kinds = [x["error_kind"] for x in s["answer"]]
        r.check(
            "strikes 1-2 invalid_args, strike 3 permanent",
            kinds == ["invalid_args", "invalid_args", "permanent"],
            kinds,
        )
        r.check("invalid calls never reach the tool layer", reached == [], reached)
        return
    by = {x["effect_id"]: x for x in s["answer"]}
    r.check(
        "results in listed order",
        list(by) == [f"tool:0.{i}" for i in range(5)],
        list(by),
    )
    r.check(
        "valid lookup ok",
        by["tool:0.0"].get("value") == {"q": "signups", "rows": 3},
        by["tool:0.0"],
    )
    r.check(
        "unknown tool -> invalid_args",
        by["tool:0.1"]["error_kind"] == "invalid_args",
        by["tool:0.1"],
    )
    r.check(
        "bad args -> invalid_args",
        by["tool:0.2"]["error_kind"] == "invalid_args",
        by["tool:0.2"],
    )
    r.check(
        "ToolFailure kind kept",
        by["tool:0.3"]["error_kind"] == "permanent",
        by["tool:0.3"],
    )
    r.check(
        "non-JSON result -> permanent",
        by["tool:0.4"]["error_kind"] == "permanent"
        and "non-JSON" in (by["tool:0.4"]["error"] or ""),
        by["tool:0.4"],
    )
    names = [x["tool"] for x in reached]
    r.check(
        "tool layer saw lookup, broken, blob only",
        names == ["lookup", "broken", "blob"],
        names,
    )
    r.check(
        "tool got a 64-char idempotency key",
        all(x["key_len"] == 64 for x in reached),
        reached,
    )


def check_fail_closed(variant, r, res):
    if variant == "registry":
        reg = res["registry"]
        r.check(
            "cycle rejected", reg["cycle"].startswith("DelegationError"), reg["cycle"]
        )
        r.check(
            "missing delegate rejected",
            reg["missing"].startswith("DelegationError"),
            reg["missing"],
        )
        return
    m = res["make_agent"]
    for label in ("write_no_ledger", "irreversible_no_ledger", "approval_no_approvals"):
        r.check(
            f"{label} refuses to build", m[label].startswith("FailClosed"), m[label]
        )
    r.check("read-only agent builds", m["read_only"] == "built", m["read_only"])


def investigation(run_id, variant, opts):
    runtime, crash, crash_step = opts.runtime, opts.crash, opts.crash_step
    if crash and runtime == "plain":
        print(
            "--crash needs a durable runtime; the plain host has no checkpoints",
            file=sys.stderr,
        )
        raise SystemExit(3)
    name = f"investigation.{runtime}" + (
        f".crash-{crash_step}-{crash.replace('/', '_').replace(':', '-')}"
        if crash
        else ""
    )
    r = Run(run_id, name)
    answer = scenario_answer()

    def scenario(mode, crash_label=None):
        env = {"CRASH_AT": crash_label} if crash_label else None
        return r.step(
            mode,
            py("-m", "tests.scenario", str(r.scratch), mode, "investigation", runtime),
            env,
        )

    plan = ["init", "start"] + (["approve"] if runtime == "langgraph" else [])
    code, res = None, None
    for mode in plan:
        code, res = scenario(mode, crash if crash and mode == crash_step else None)
        if crash and mode == crash_step:
            r.check(f"CRASH_AT={crash} killed {mode} (exit 9)", code == 9, code)
            code, res = scenario("resume")  # the resumed step must reach the same state
        if r.stub or not r.check(f"{mode} exit 0", code == 0, code):
            return r.finish()
        if mode == "start" and runtime == "langgraph":
            reqs = res["status"].get("requests", [])
            r.check("start pauses with one approval", len(reqs) == 1, res["status"])
            if reqs:
                q = reqs[0]
                r.check(
                    "approval is for pause_campaign by the fixer",
                    q["tool"] == "pause_campaign"
                    and q["scope"]["path"][:1] == ["agent:0.1"],
                    q,
                )
                r.check(
                    "args hash is sha256", len(q["args_hash"]) == 64, q["args_hash"]
                )
            r.check(
                "nothing paused before approval",
                service_actions(r.scratch) == [],
                service_actions(r.scratch),
            )
    final = res["status"]["result"]
    r.check(
        "run done with the scenario answer",
        final["status"] == "done" and final["answer"] == answer,
        final,
    )
    actions = service_actions(r.scratch)
    r.check(
        "campaign paused exactly once",
        [a[1] for a in actions] == ["spring_promo"],
        actions,
    )
    counts = Counter((r.scratch / "executions.log").read_text().splitlines())
    if not crash:
        r.check(
            "every model and tool call ran once",
            all(n == 1 for n in counts.values()),
            dict(counts),
        )
    events = res.get("events") or []
    finishes = [e for e in events if e.get("type") == "RUN_FINISHED"]
    r.check(
        "AG-UI stream ends RUN_FINISHED success",
        bool(finishes) and finishes[-1]["outcome"]["type"] == "success",
        [e.get("type") for e in events],
    )
    run_ids = {o["ctx"]["run_id"] for o in res.get("observer", []) if "ctx" in o}
    r.check("observer saw one run id", len(run_ids) == 1, sorted(run_ids))
    return r.finish({"answer_expected": answer})


def ledger(run_id, variant, opts):
    """Kill a write tool after its side effect, resume in a fresh process (C1, inv 6)."""
    r = Run(run_id, f"ledger.{variant}")

    def step(mode, env=None):
        return r.step(
            mode, py(str(DRIVE), "ledger", variant, str(r.scratch), mode), env
        )

    code, _ = step("run", {"CRASH_AT": "ledger.after_commit"})
    if r.stub or not r.check("run killed after the commit (exit 9)", code == 9, code):
        return r.finish()
    first = service_calls(r.scratch)
    r.check("the service committed once before the kill", len(first) == 1, first)
    r.check(
        "ledger holds the key as started",
        ledger_rows(r.scratch) == [(k, "started") for k in first],
        ledger_rows(r.scratch),
    )
    code, res = step("resume")
    if r.stub or not r.check("resume exit 0", code == 0, code) or res is None:
        return r.finish()
    key, result = res["key"], res["result"]
    calls, actions = service_calls(r.scratch), service_actions(r.scratch)
    r.check("resume is the step's attempt 2", res["attempt"] == 2, res["attempt"])
    r.check("one campaign action", actions == [(key, "spring_promo")], actions)
    if variant == "idempotent":
        r.check(
            "rerun with the same key (the service deduped)",
            calls == [key, key],
            calls,
        )
        r.check(
            "result is the tool's value",
            result.get("value") == "paused spring_promo",
            result,
        )
        r.check(
            "ledger done", (res["ledger"] or {}).get("status") == "done", res["ledger"]
        )
    else:
        r.check("tool not run again", calls == [key], calls)
        r.check(
            "result is unknown_outcome",
            result.get("error_kind") == "unknown_outcome",
            result,
        )
        r.check(
            "ledger still started",
            (res["ledger"] or {}).get("status") == "started",
            res["ledger"],
        )
    return r.finish()


def check_subagents(variant, r, res):
    s, folded = res["status"]["result"], res["parent_folded"]
    r.check("parent run done", s["status"] == "done", s)
    r.check("parent folded one batch", len(folded) == 1, len(folded))
    if not folded:
        return
    results = folded[0]
    if variant == "parallel":
        r.check(
            "children got only their task",
            res["child_tasks"] == {"analyst": ["analyse"], "checker": ["check"]},
            res["child_tasks"],
        )
        r.check(
            "the second-listed child finished first",
            [p[0] for p in res["finish_order"]] == ["agent:0.1", "agent:0.0"],
            res["finish_order"],
        )
        r.check(
            "results joined in listed order",
            [x["effect_id"] for x in results] == ["agent:0.0", "agent:0.1"],
            [x["effect_id"] for x in results],
        )
        r.check(
            "each child's answer in its own slot (no swap)",
            [x["value"]["answer"] for x in results] == ["analyst", "checker"]
            and all(x["error_kind"] is None for x in results),
            results,
        )
        r.check(
            "each child's tool call carries its own path",
            sorted(res["tool_paths"])
            == [["agent:0.0", "tool:0.0"], ["agent:0.1", "tool:0.0"]],
            res["tool_paths"],
        )
        return
    child = results[0]
    r.check("stopped child is permanent", child["error_kind"] == "permanent", child)
    r.check(
        "child status stopped", child["value"]["status"] == "stopped", child["value"]
    )
    r.check(
        "side effects from the ledger under the child's path",
        child["value"]["side_effects"]
        == [
            {
                "path": ["agent:0.0", "tool:0.0"],
                "tool": "pause_campaign",
                "status": "done",
            }
        ],
        child["value"]["side_effects"],
    )


def check_simple(variant, r, res):
    lead = ["llm:0", "llm:1"]
    expected = {
        "RuleCounter": (
            "Counter said: [rule-based counter] 4 words",
            sorted([*lead, "agent:0.0", "agent:0.0/tool:0.0"]),
        ),
        "counter.md": (
            "Counter said: [LLM counter] 4 words",
            sorted(
                [
                    *lead,
                    "agent:0.0",
                    "agent:0.0/llm:0",
                    "agent:0.0/llm:1",
                    "agent:0.0/tool:0.0",
                ]
            ),
        ),
    }
    for counter, (answer, paths) in expected.items():
        got = res["runs"][counter]
        r.check(f"{counter}: answer", got["answer"] == answer, got["answer"])
        r.check(f"{counter}: effect paths", got["paths"] == paths, got["paths"])
    explained = res["explain"]
    r.check("host runtime", explained["runtime"] == variant, explained["runtime"])
    lead_entry = explained["agents"]["lead"]
    r.check(
        "lead got a generated ask_counter tool described by counter.md",
        [(t["name"], t["description"]) for t in lead_entry["tools"]]
        == [("ask_counter", "Count words in a text")],
        lead_entry["tools"],
    )
    counter_entry = explained["agents"]["counter"]
    r.check(
        "the layer added the counter's permissions",
        [(e["type"], e["added_by"]) for e in counter_entry["extensions"]]
        == [("PermissionsExtension", "harness")],
        counter_entry["extensions"],
    )
    r.check(
        "count_words is the tool port's one function",
        explained["tool_port"] == {"count_words": "examples.counter.demo.count_words"},
        explained["tool_port"],
    )


def check_model(variant, r, res):
    result = res["status"]["result"]
    r.check(
        "answer through PydanticAIModel",
        result["answer"] == "Counter said: [LLM counter] 4 words",
        result["answer"],
    )
    calls = res["model_calls"]
    paths = [c["path"] for c in calls]
    expected = ["llm:0", "agent:0.0/llm:0", "agent:0.0/llm:1", "llm:1"]
    r.check("four model calls, lead and counter", paths == expected, paths)
    r.check(
        "every call names the model that answered",
        {c["model"] for c in calls} == {"claude-sonnet-4-5"},
        [c["model"] for c in calls],
    )
    tokens = [
        [c["usage"][k] for k in ("input", "output", "cache_read", "cache_write")]
        for c in calls
    ]
    r.check(
        "usage carries input, output and cache tokens",
        tokens == [[1000, 50, 600, 200]] * 4,
        tokens,
    )
    costs = [c["usage"]["cost_usd"] for c in calls]
    r.check(
        "every call has a cost from genai-prices",
        all(c is not None and float(c) > 0 for c in costs),
        costs,
    )
    r.check(
        "thinking signatures go back to the provider in the transcript",
        res["signatures_sent_back"] == [[], [], ["sig-2"], ["sig-1"]],
        res["signatures_sent_back"],
    )


def subagents(run_id, variant, opts):
    """parallel/stopped on PlainHost; crash kills one child on LangGraphHost (inv 5)."""
    if variant != "crash":
        return simple("subagents", check_subagents)(run_id, variant, opts)
    r = Run(run_id, "subagents.crash")

    def step(mode, env=None):
        return r.step(
            mode, py(str(DRIVE), "subagents", "crash", str(r.scratch), mode), env
        )

    label = "subagents.analyst.tool:1.0"
    code, _ = step("start", {"CRASH_AT": label})
    if r.stub or not r.check(
        "start killed inside the analyst's 2nd step (exit 9)", code == 9, code
    ):
        return r.finish()
    log = r.scratch / "executions.log"
    before = Counter(log.read_text().splitlines())
    r.check(
        "before the kill the checker finished and the analyst is in its 2nd step",
        before
        == Counter(
            [
                "tool agent:0.0/tool:0.0",
                "tool agent:0.0/tool:1.0",
                "tool agent:0.1/tool:0.0",
                "tool agent:0.1/tool:1.0",
            ]
        ),
        dict(before),
    )
    code, res = step("resume")
    if r.stub or not r.check("resume exit 0", code == 0, code) or res is None:
        return r.finish()
    s = (res.get("status") or {}).get("result") or {}
    r.check("parent run done", s.get("status") == "done", res)
    r.check(
        "each child's own last result in its own slot (no swap)",
        s.get("answer")
        == ["result from agent:0.0/tool:1.0", "result from agent:0.1/tool:1.0"],
        s.get("answer"),
    )
    after = Counter(log.read_text().splitlines())
    r.check(
        "only the in-flight step repeated",
        after == before + Counter(["tool agent:0.0/tool:1.0"]),
        dict(after),
    )
    code, again = step("resume")
    r.check(
        "the finished run can't be resumed again",
        code == 0 and (again or {}).get("error") == "RuntimeError",
        again,
    )
    return r.finish()


def replay(run_id, variant, opts):
    """Record a run, then replay it unchanged and with one change, each in a fresh
    process, with a model and tools that raise on any call (E2, ADR 0026)."""
    r = Run(run_id, f"replay.{variant}")

    def step(mode):
        return r.step(mode, py(str(DRIVE), "replay", variant, str(r.scratch), mode))

    code, rec = step("record")
    if r.stub or not r.check("record exit 0", code == 0, code) or rec is None:
        return r.finish()
    recorded = (rec.get("status") or {}).get("result") or {}
    r.check(
        "the recorded run is done",
        recorded.get("status") == "done" and recorded.get("answer") == "Published.",
        recorded,
    )
    paths = ["agent:0.1/llm:0", "llm:0", "llm:1", "llm:2", "tool:0.0", "tool:1.0"]
    r.check(
        "every model and tool result recorded once, at attempt 1",
        rec.get("recordings")
        == sorted([p, 1, "tool" if "tool:" in p else "model"] for p in paths),
        rec.get("recordings"),
    )
    executions = Counter((r.scratch / "executions.log").read_text().splitlines())
    code, same = step("replay")
    if r.stub or not r.check("replay exit 0", code == 0, code) or same is None:
        return r.finish()
    public = same.get("public_record") or {}
    r.check(
        "public record matches the finished result",
        public.get("run_id") == rec["status"]["run_id"]
        and public.get("input") == "Why did signups drop?"
        and all(
            public.get(field) == recorded.get(field)
            for field in ("answer", "status", "usage")
        ),
        {
            key: public.get(key)
            for key in ("run_id", "input", "answer", "status", "usage")
        },
    )
    effects = {effect["kind"]: effect["result"] for effect in public.get("effects", [])}
    outcome = [
        (item["path"], item["tool"], item["status"])
        for item in public.get("outcome", [])
    ]
    r.check(
        "public record includes the delegate, approval and committed write",
        "agent:helper" in effects
        and effects.get("human", {}).get("approved") is True
        and effects.get("tool:publish") == "published"
        and outcome == [("tool:1.0", "publish", "done")],
        [list(effects), outcome],
    )
    stamp_agents = sorted(stamp["agent"] for stamp in public.get("stamps", []))
    r.check(
        "public record carries stamps and trace",
        stamp_agents == ["helper", "lead"] and len(public.get("trace_id") or "") == 32,
        [stamp_agents, public.get("trace_id")],
    )
    r.check(
        "the replay gives the recorded result with no live call",
        same.get("report")
        == {"result": recorded, "first_divergence": None, "live_calls": 0},
        same.get("report"),
    )
    code, changed = step("change")
    if r.stub or not r.check("change exit 0", code == 0, code) or changed is None:
        return r.finish()
    r.check(
        "a changed helper prompt stops at the helper's first model call",
        changed.get("report")
        == {
            "result": None,
            "first_divergence": ["agent:0.1", "llm:0"],
            "live_calls": 0,
        },
        changed.get("report"),
    )
    r.check(
        "neither replay reached the model",
        (same.get("model_requests"), changed.get("model_requests")) == (0, 0),
        [same.get("model_requests"), changed.get("model_requests")],
    )
    code, trial = step("trial")
    if r.stub or not r.check("eval exit 0", code == 0, code) or trial is None:
        return r.finish()
    cases = trial["cases"]
    trials = cases[0]["trials"]
    records = [item["record"] for item in trials]
    r.check(
        "the recorded case passed both trials on fresh threads",
        len(records) == 2
        and cases[0]["error"] is None
        and trial["pass_hat_k"] == 1
        and len({record["thread_id"] for record in records} | {public["thread_id"]})
        == 3
        and len({record["run_id"] for record in records} | {public["run_id"]}) == 3,
        trial,
    )
    r.check(
        "both trials used the frozen write result",
        len(records) == 2
        and all(
            any(
                effect["kind"] == "tool:publish" and effect["result"] == "published"
                for effect in record["effects"]
            )
            for record in records
        ),
    )
    after = Counter((r.scratch / "executions.log").read_text().splitlines())
    r.check(
        "no tool or model ran again (publish ran once, at record)",
        after == executions and after["tool publish"] == 1,
        dict(after),
    )
    return r.finish()


def cost(run_id, variant, opts):
    """A capped run with a sub-agent stops at its cap with its side effects listed;
    its replay, in a fresh process, stops at the same step with no live call (K11)."""
    r = Run(run_id, f"cost.{variant}")

    def step(mode):
        return r.step(mode, py(str(DRIVE), "cost", variant, str(r.scratch), mode))

    code, ran = step("run")
    if r.stub or not r.check("run exit 0", code == 0, code) or ran is None:
        return r.finish()
    s = (ran.get("status") or {}).get("result") or {}
    r.check(
        "stopped: cost budget spent",
        (s.get("status"), s.get("error")) == ("stopped", "cost budget spent"),
        s,
    )
    r.check(
        "the run's cap (0.03) beat the agent's (0.05): three calls, no fourth",
        ran.get("model_paths") == ["llm:0", "agent:0.1/llm:0", "agent:0.1/llm:1"],
        ran.get("model_paths"),
    )
    usage = s.get("usage") or {}
    r.check(
        "usage sums the sub-agent's calls: 3 calls, 0.03",
        usage.get("input") == 300 and str(usage.get("cost_usd")) == "0.03",
        usage,
    )
    r.check(
        "the stopped run lists both notes, the sub-agent's included",
        s.get("side_effects")
        == [
            {"path": ["agent:0.1", "tool:0.0"], "tool": "note", "status": "done"},
            {"path": ["tool:0.0"], "tool": "note", "status": "done"},
        ],
        s.get("side_effects"),
    )
    executions = Counter((r.scratch / "executions.log").read_text().splitlines())
    code, again = step("replay")
    if r.stub or not r.check("replay exit 0", code == 0, code) or again is None:
        return r.finish()
    r.check(
        "the replay stops at the same step with the same result and no live call",
        again.get("report") == {"result": s, "first_divergence": None, "live_calls": 0},
        again.get("report"),
    )
    r.check("the replay never reached the model", again.get("model_requests") == 0)
    after = Counter((r.scratch / "executions.log").read_text().splitlines())
    r.check(
        "no note was written again",
        after == executions and after["tool note"] == 2,
        dict(after),
    )
    return r.finish()


# ---- M1b journeys -------------------------------------------------------------

SECRET = "verify-secret-0d1f"  # what `fetch` resolves; must never be stored
SECRET_ENV = {"VERIFY_TOKEN": SECRET}


def m1b_step(r, journey, variant, step, env=None):
    argv = py(str(DRIVE), journey, variant, str(r.scratch), step)
    return r.step(step, argv, {**SECRET_ENV, **(env or {})})


def stored_secret(scratch):
    """Files in the data dir that hold the secret's bytes."""
    return [
        str(p.relative_to(scratch))
        for p in sorted(scratch.rglob("*"))
        if p.is_file() and SECRET.encode() in p.read_bytes()
    ]


def m1b_done(r, status, answer):
    s = (status or {}).get("result") or {}
    return r.check(
        f"the run is done with {answer!r}",
        (s.get("status"), s.get("answer")) == ("done", answer),
        s,
    )


def postgres(run_id, variant, opts):
    """A paused run on LangGraphHost over Postgres, resumed in a fresh process
    that is killed after its last model call, then resumed again (ADR 0046)."""
    r = Run(run_id, f"postgres.{variant}")
    code, started = m1b_step(r, "postgres", variant, "start")
    if not r.check("start exit 0", code == 0, code) or started is None:
        return r.finish()
    requests = (started.get("status") or {}).get("requests") or []
    r.check(
        "paused on the publish approval",
        [q.get("tool") for q in requests] == ["publish"],
        requests,
    )
    code, _ = m1b_step(
        r, "postgres", variant, "resume", {"CRASH_AT": "after_llm:/llm:1"}
    )
    r.check("the resume was killed (exit 9)", code == 9, code)
    code, done = m1b_step(r, "postgres", variant, "resume")
    if not r.check("second resume exit 0", code == 0, code) or done is None:
        return r.finish()
    m1b_done(r, done.get("status"), "Published.")
    executions = Counter((r.scratch / "executions.log").read_text().splitlines())
    r.check(
        "publish ran once; only the killed model call ran again",
        executions["tool publish"] == 1 and executions["llm /llm:1"] == 2,
        dict(executions),
    )
    code, seen = m1b_step(r, "postgres", variant, "inspect")
    if not r.check("inspect exit 0", code == 0, code) or seen is None:
        return r.finish()
    tables = seen.get("tables") or {}
    (r.scratch / "postgres-tables.json").write_text(json.dumps(tables, indent=2))
    r.check(
        "the publish entry is done in the Postgres ledger",
        [row[1] for row in tables.get("ledger", [])] == ["done"],
        tables.get("ledger"),
    )
    r.check(
        "three executions took the thread: token 3",
        tables.get("thread_fences") == [[THREAD, "3"]],
        tables.get("thread_fences"),
    )
    r.check(
        "the checkpoints and the host's tables are in the schema",
        all(tables.get(t) for t in ("checkpoints", "langgraph_runs", "recordings")),
        sorted(t for t, rows in tables.items() if rows),
    )
    r.check("no table holds the secret", SECRET not in json.dumps(tables))
    return r.finish()


def credentials(run_id, variant, opts):
    """A tool resolves the run's secret at use; it reaches no store, and the run
    replays with no secret set (K6, ADR 0049)."""
    r = Run(run_id, f"credentials.{variant}")
    code, ran = m1b_step(r, "credentials", variant, "run")
    if not r.check("run exit 0", code == 0, code) or ran is None:
        return r.finish()
    m1b_done(r, ran.get("status"), "Published.")
    digest = hashlib.sha256(SECRET.encode()).hexdigest()[:12]
    log = (r.scratch / "executions.log").read_text().splitlines()
    r.check(
        "fetch got the secret, acting for the run's user",
        f"tool fetch u-verify {digest}" in log,
        log,
    )
    r.check("no file in the data dir holds the secret", not stored_secret(r.scratch))
    code, again = m1b_step(r, "credentials", variant, "replay", {"VERIFY_TOKEN": ""})
    if not r.check("replay exit 0", code == 0, code) or again is None:
        return r.finish()
    report = again.get("report") or {}
    r.check(
        "the replay needs no secret: same result, no live call",
        report.get("live_calls") == 0
        and report.get("first_divergence") is None
        and report.get("result") == (ran.get("status") or {}).get("result"),
        report,
    )
    r.check(
        "no tool ran again",
        (r.scratch / "executions.log").read_text().splitlines() == log,
    )
    return r.finish()


def tracing(run_id, variant, opts):
    """A paused run and its resume, in two processes, export one trace (P4)."""
    r = Run(run_id, f"tracing.{variant}")
    code, started = m1b_step(r, "tracing", variant, "start")
    if not r.check("start exit 0", code == 0, code) or started is None:
        return r.finish()
    code, done = m1b_step(r, "tracing", variant, "resume")
    if not r.check("resume exit 0", code == 0, code) or done is None:
        return r.finish()
    m1b_done(r, done.get("status"), "Published.")
    code, read = m1b_step(r, "tracing", variant, "spans")
    spans = (read or {}).get("spans") or []
    names = sorted(s["name"] for s in spans)
    r.check(
        "an agent span, both tool spans and the approval's two point spans",
        names
        == [
            "approval.requested",
            "approval.resolved",
            "execute_tool fetch",
            "execute_tool publish",
            "invoke_agent lead",
        ],
        names,
    )
    r.check(
        "both processes exported into one trace",
        len({s["trace_id"] for s in spans}) == 1,
        sorted({s["trace_id"] for s in spans}),
    )
    roots = [s for s in spans if s["parent_id"] is None]
    r.check(
        "every other span hangs off the lead's span",
        [s["name"] for s in roots] == ["invoke_agent lead"]
        and all(s["parent_id"] == roots[0]["span_id"] for s in spans if s not in roots),
        [(s["name"], s["parent_id"]) for s in spans],
    )
    r.check(
        "no span carries the task or the secret (content is off by default)",
        not any(x in json.dumps(spans) for x in ("signups report", SECRET)),
    )
    return r.finish()


def fence(run_id, variant, opts):
    """While one process runs a thread, another gets ThreadBusy; each execution
    that takes the thread bumps its token by one (C6, ADR 0050)."""
    r = Run(run_id, f"fence.{variant}")
    code, res = m1b_step(r, "fence", variant, "busy")
    if not r.check("busy exit 0", code == 0, code) or res is None:
        return r.finish()
    r.check(
        "a second caller got ThreadBusy while the holder ran",
        "running elsewhere" in (res.get("busy") or ""),
        res.get("busy"),
    )
    m1b_done(r, (res.get("held") or {}).get("status"), "done")
    m1b_done(r, res.get("again"), "done")
    waits = [
        line
        for line in (r.scratch / "executions.log").read_text().splitlines()
        if line.startswith("tool wait")
    ]
    r.check(
        "the holder's process and then the caller's ran the tool, once each",
        len(waits) == 2 and waits[0] != waits[1],
        waits,
    )
    code, read = m1b_step(r, "fence", variant, "tokens")
    r.check(
        "two executions took the thread; the refused one bumped nothing",
        (read or {}).get("tokens") == [[THREAD, 2]],
        read,
    )
    return r.finish()


def mcp(run_id, variant, opts):
    """An agent file's MCP server tool reaches the model and runs once; the
    replay, with the server down, needs no live call (P3, ADR 0059)."""
    r = Run(run_id, f"mcp.{variant}")
    code, ran = m1b_step(r, "mcp", variant, "run")
    if not r.check("run exit 0", code == 0, code) or ran is None:
        return r.finish()
    m1b_done(r, ran.get("status"), "found")
    r.check(
        "the model saw the server's lookup tool",
        ran.get("tools_seen") == ["final_answer", "lookup"],
        ran.get("tools_seen"),
    )
    r.check(
        "the tool's text reached the model; the server got one call",
        (ran.get("tool_reply"), ran.get("server_calls")) == ("found", 1),
        [ran.get("tool_reply"), ran.get("server_calls")],
    )
    code, again = m1b_step(r, "mcp", variant, "replay")
    if not r.check("replay exit 0", code == 0, code) or again is None:
        return r.finish()
    report = again.get("report") or {}
    r.check(
        "the replay gives the recorded result with no live call",
        report
        == {
            "result": (ran.get("status") or {}).get("result"),
            "first_divergence": None,
            "live_calls": 0,
        },
        report,
    )
    r.check(
        "neither the model nor the server was called again",
        (again.get("model_requests"), again.get("server_calls")) == (0, 1),
        [again.get("model_requests"), again.get("server_calls")],
    )
    return r.finish()


def ledger_rows(scratch):
    db = scratch / "harness.sqlite"
    if not db.exists():
        return []
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
        return conn.execute("select key, status from ledger order by key").fetchall()


def service_calls(scratch):
    db = scratch / "service.sqlite"
    if not db.exists():
        return []
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
        return [row[0] for row in conn.execute("select key from calls order by rowid")]


def service_actions(scratch):
    db = scratch / "service.sqlite"
    if not db.exists():
        return []
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
        return conn.execute("select key, campaign from actions order by key").fetchall()


# ---- J1–J3: the reference agents (building blocks, ADR 0068) ----------------------


def journey_spec(name):
    """scripts/journeys/<name>.json, written by the agent's ticket (#157–#159)."""
    path = SKILL / "scripts" / "journeys" / f"{name}.json"
    return json.loads(path.read_text()) if path.exists() else None


def model_calls(scratch):
    path = scratch / "executions.log"
    lines = path.read_text().splitlines() if path.exists() else []
    return Counter(line for line in lines if line.startswith("llm "))


def run_files(scratch, path):
    """The saved outputs at `path`, one per run that saved one (F5)."""
    db = scratch / "home" / "harness.sqlite"
    if not db.exists():
        return []
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
        try:
            rows = conn.execute("select data from run_files where path = ?", (path,))
            return [bytes(data).decode() for (data,) in rows]
        except sqlite3.OperationalError:  # no run file was ever saved
            return []


def reference_journey(name):
    """A reference agent from examples/, scripted, one fresh process per step: each
    turn runs to done, approving what it asks; the journey's `crash` label kills
    its `crash_turn`, and a resume in a new process finishes it."""

    def run(run_id, variant, opts):
        r = Run(run_id, f"{name}.{variant}")
        spec = journey_spec(name) or {"turns": [{}]}
        answer = None
        for k, turn in enumerate(spec["turns"]):
            before = model_calls(r.scratch)
            crash = spec.get("crash") if k == spec.get("crash_turn", 0) else None
            answer_crash = crash and spec.get("crash_on_answer", False)
            start_crash = crash if not answer_crash else None
            argv = py(str(DRIVE), name, variant, str(r.scratch), f"turn-{k}")
            code, res = r.step(
                f"turn-{k}", argv, {"CRASH_AT": start_crash} if start_crash else None
            )
            if r.stub:
                return r.finish()
            views = list((res or {}).get("seen", []))  # what each model call saw
            if start_crash:
                r.check(f"turn {k} killed at {crash}", code == 9, code)
                argv = py(str(DRIVE), name, variant, str(r.scratch), f"resume-{k}")
                code, res = r.step(f"resume-{k}", argv)
                views += (res or {}).get("seen", [])
            for _ in range(5):
                if not (res and "requests" in res.get("status", {})):
                    break
                argv = py(str(DRIVE), name, variant, str(r.scratch), f"approve-{k}")
                code, res = r.step(
                    f"approve-{k}", argv, {"CRASH_AT": crash} if answer_crash else None
                )
                if answer_crash:
                    answer_crash = False
                    r.check(
                        f"turn {k} killed at {crash} after answering", code == 9, code
                    )
                    argv = py(str(DRIVE), name, variant, str(r.scratch), f"resume-{k}")
                    code, res = r.step(f"resume-{k}", argv)
                views += (res or {}).get("seen", [])
            for choice in turn.get("choices", {}).values():
                for value in choice.values():
                    r.check(
                        f"turn {k}'s model saw the choice {value!r}",
                        any(
                            value in view
                            and ("verify chose" in view or "verify answered" in view)
                            for view in views
                        ),
                        views[-1:],
                    )
            # An earlier turn on the thread reaches this turn's model (ADR 0095).
            for wanted in turn.get("sees", []):
                r.check(
                    f"turn {k}'s model saw {wanted!r}",
                    bool(views) and all(wanted in view for view in views),
                    views[-1:],
                )
            result = ((res or {}).get("status") or {}).get("result") or {}
            r.check(f"turn {k} is done", result.get("status") == "done", result)
            answer = result.get("answer")
            # A kill after a model call returns loses that call: it runs once more
            # on the resume, and no other call runs twice.
            killed = "llm " + crash.removeprefix("after_llm:") if crash else None
            twice = {
                c: n
                for c, n in (model_calls(r.scratch) - before).items()
                if n > (2 if c == killed else 1)
            }
            r.check(
                f"turn {k}: no model call ran twice"
                + (f", except the killed {killed!r} once more" if killed else ""),
                not twice,
                twice,
            )
        if "answer" in spec:
            r.check(
                "the last answer is the journey's", answer == spec["answer"], answer
            )
        if "answer_contains" in spec:
            wanted = str(spec["answer_contains"])
            r.check(
                f"the last answer names {wanted!r}",
                wanted in json.dumps(answer),
                answer,
            )
        for path, wanted in spec.get("run_files", {}).items():  # large outputs (F5)
            saved = run_files(r.scratch, path)
            r.check(
                f"the output saved at {path} holds {wanted!r} in full",
                any(wanted in text for text in saved),
                [len(text) for text in saved],
            )
        for path, wanted in spec.get("files", {}).items():  # applied workspaces (F2)
            target = r.scratch / name / path
            text = target.read_text() if target.is_file() else None
            r.check(f"{path} holds {wanted!r}", wanted in (text or ""), text)
        for command in spec.get("commands", []):  # e.g. the toy project's tests
            done = subprocess.run(
                command["argv"],
                cwd=r.scratch / name / command.get("cwd", "."),
                capture_output=True,
                text=True,
                check=False,
            )
            r.check(
                f"{' '.join(command['argv'])} exits 0",
                done.returncode == 0,
                done.stdout[-500:],
            )
        return r.finish()

    return run


# ---- J4: the run API in a real server process (M2a, #179) ------------------------


def server_journey(run_id, variant, opts):
    """tests/server_app.py's journey server under uvicorn, driven over HTTP only, one
    fresh process per step, killed (SIGKILL) and restarted between steps: start a
    run, steer it while its tool holds, approve its pause, stream it across both
    segments and a dropped connection, then cancel a second run mid-tool."""
    import socket

    import httpx

    r = Run(run_id, f"server.{variant}")
    folder = r.scratch / "server"
    folder.mkdir(parents=True, exist_ok=True)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    headers = {"X-Test-User": "alice", "X-Test-Tenant": "acme"}
    server = {"proc": None}

    def up():
        log = (folder / "server.log").open("ab")
        env = {k: v for k, v in os.environ.items() if k != "CRASH_AT"}
        env["PYTHONPATH"] = str(ROOT)
        server["proc"] = subprocess.Popen(
            py("-m", "tests.server_app", str(folder), "journey", str(port)),
            cwd=ROOT,
            env=env,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
        deadline = time.time() + 60
        while time.time() < deadline:
            if server["proc"].poll() is not None:
                break
            try:
                # After SIGKILL, the old socket can briefly accept a TCP
                # connection. Wait for an HTTP response from the new server.
                if httpx.get(f"{url}/openapi.json", timeout=1).is_success:
                    return True
            except httpx.TransportError:
                pass
            time.sleep(0.1)
        return r.check(
            "the server starts", False, (folder / "server.log").read_text()[-2000:]
        )

    def down():
        proc = server["proc"]
        if proc is not None and proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
        server["proc"] = None

    def restart(label):
        down()
        return r.check(f"{label}: the server restarts", up())

    def step(label, op, *args):
        _, res = r.step(
            label, py(str(DRIVE), "server", variant, str(r.scratch), op, url, *args)
        )
        return res or {}

    def log_count(line):
        path = folder / "executions.log"
        return path.read_text().splitlines().count(line) if path.exists() else 0

    def until(label, ok, seconds=30):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if ok():
                return r.check(label, True)
            time.sleep(0.1)
        return r.check(label, False)

    def status_of(thread, run):
        listed = httpx.get(f"{url}/threads/{thread}/runs", headers=headers, timeout=10)
        found = (
            [x for x in listed.json() if x["run_id"] == run]
            if listed.is_success
            else []
        )
        return found[0]["status"] if found else None

    def seen():
        path = folder / "model.jsonl"
        return (
            [json.loads(x) for x in path.read_text().splitlines()]
            if path.exists()
            else []
        )

    try:
        if not up():
            return r.finish()
        first_task = "Publish the signups report"
        started = step("start", "start", first_task)
        if r.stub:
            return r.finish()
        thread, run = started.get("thread"), started.get("run_id")
        if not r.check("a run starts", started.get("code") == 200 and run, started):
            return r.finish()
        until("the run reaches its tool", lambda: log_count("tool hold:draft") == 1)
        dropped = step("stream-drop", "drop", thread, run)
        if not r.check(
            "the live stream opens with RUN_STARTED",
            dropped.get("event") == "RUN_STARTED" and "id" in dropped,
            dropped,
        ):
            return r.finish()
        steered = step("steer", "steer", thread, run)
        r.check("the steer is accepted", steered.get("code") == 200, steered)
        if r.stub:
            return r.finish()
        message = steered.get("message")
        (folder / "open").touch()
        until("the run goes on", lambda: log_count("llm /llm:2") == 1)
        (folder / "open").unlink()
        until("the run pauses", lambda: status_of(thread, run) == "paused")

        if not restart("paused"):
            return r.finish()
        first = step("stream-paused", "stream", thread, run).get("events", [])
        ids = [e["id"] for e in first]
        r.check(
            "the stream's ids grow, once each", ids == sorted(set(ids)) and ids, ids
        )
        last = first[-1]["data"] if first else {}
        r.check(
            "the pause comes out as interrupts",
            last.get("outcome", {}).get("type") == "interrupt",
            last,
        )
        approved = step("approve", "approve", thread, run)
        r.check("the approval is accepted", approved.get("code") == 200, approved)
        until("the run finishes", lambda: status_of(thread, run) == "done")
        r.check(
            "the approved write ran once", log_count("tool publish:signups +4%") == 1
        )

        if not restart("done"):
            return r.finish()
        whole = step("stream-done", "stream", thread, run).get("events", [])
        r.check(
            "the whole stream starts with the first segment",
            whole[: len(first)] == first,
        )
        r.check(
            "every event once", len({e["id"] for e in whole}) == len(whole), len(whole)
        )
        rest = step("stream-reconnect", "stream", thread, run, str(dropped["id"]))
        r.check(
            "a reconnect gets all remaining events across both segments",
            rest.get("code") == 200 and [dropped, *rest.get("events", [])] == whole,
        )
        views = {tuple(x["path"]): x["text"] for x in seen()}
        r.check(
            "the steer reached the next model call, once",
            bool(message)
            and message not in views.get(("llm:0",), "")
            and message not in views.get(("llm:1",), "")
            and views.get(("llm:2",), "").count(message) == 1,
        )

        second_task = "Publish again"
        other = step("start-second", "start", second_task, thread)
        second_thread, second = other.get("thread"), other.get("run_id")
        if not r.check(
            "a fresh run starts on the same thread",
            other.get("code") == 200 and second_thread == thread and second != run,
            other,
        ):
            return r.finish()
        until(
            "the second run reaches its tool", lambda: log_count("tool hold:draft") == 2
        )
        first_turns = [x["text"] for x in seen() if x["path"] == ["llm:0"]]
        r.check(
            "the fresh run only sees its own task",
            len(first_turns) == 2
            and first_task in first_turns[0]
            and second_task in first_turns[1]
            and first_task not in first_turns[1],
            first_turns,
        )
        cancelled = step("cancel", "cancel", second_thread, second)
        r.check("the cancel is accepted", cancelled.get("code") == 200, cancelled)
        (folder / "open").touch()
        until(
            "the second run stops",
            lambda: status_of(second_thread, second) == "stopped",
        )

        if not restart("stopped"):
            return r.finish()
        listed = step("runs-second", "runs", second_thread, second).get("runs", [])
        r.check(
            "the thread retains the done run and lists the fresh run as stopped",
            [(x.get("run_id"), x.get("status")) for x in listed]
            == [(run, "done"), (second, "stopped")],
            listed,
        )
        events = step("stream-second", "stream", second_thread, second).get(
            "events", []
        )
        starts = {
            e["data"]["toolCallId"] for e in events if e["event"] == "TOOL_CALL_START"
        }
        results = {
            e["data"]["toolCallId"] for e in events if e["event"] == "TOOL_CALL_RESULT"
        }
        r.check("the held tool finished", starts == results and bool(starts))
        result = events[-1]["data"].get("result", {}) if events else {}
        r.check(
            "the run ended as cancelled", result.get("error") == "cancelled", result
        )
        counts = {
            p: log_count(f"llm /{p}") for p in ("llm:0", "llm:1", "llm:2", "llm:3")
        }
        r.check(
            "no model call ran twice",
            counts == {"llm:0": 2, "llm:1": 2, "llm:2": 1, "llm:3": 1},
            counts,
        )
    finally:
        down()
    return r.finish()


# ---- J5: workers (M2b, #53) ---------------------------------------------------


def workers(run_id, variant, opts):
    """J5: two worker processes on Postgres; one is killed mid-run and the other
    finishes the run, after the lease expires, with a higher fencing number (S7)."""
    r = Run(run_id, f"workers.{variant}")
    code, res = m1b_step(r, "workers", variant, "run")
    if r.stub or not r.check("run exit 0", code == 0, code) or res is None:
        return r.finish()
    r.check("w1 was killed in its second step (exit 9)", res.get("killed") == 9)
    m1b_done(r, res.get("status"), "a b")
    claims = res.get("claims") or []
    r.check(
        "w1 claimed the run, then w2 took it over with a higher token",
        [c.get("worker") for c in claims] == ["w1", "w2"]
        and claims[1]["token"] > claims[0]["token"]
        and {c.get("run_id") for c in claims} == {res.get("run_id")},
        claims,
    )
    executions = res.get("executions") or {}
    r.check(
        "only the step in flight ran again; no model call ran twice",
        executions.get("tool step:a") == 1
        and executions.get("tool step:b") == 2
        and all(n == 1 for k, n in executions.items() if k.startswith("llm ")),
        executions,
    )
    return r.finish()


# ---- J6: the data agent (M3, #229) -----------------------------------------------


def data_agent_journey(run_id, variant, opts):
    """J6: the data agent in fresh processes on LangGraph: pauses at a day spend
    limit, is answered with `just resume --answer <id> allow`, is killed
    mid-investigation, resumed, and finishes with a cited answer."""
    r = Run(run_id, f"data_agent.{variant}")
    code, started = m1b_step(r, "data_agent", variant, "start")
    if r.stub or not r.check("start exit 0", code == 0, code) or started is None:
        return r.finish()
    requests = (started.get("status") or {}).get("requests") or []
    r.check(
        "the run paused at the spend limit with one question",
        [q.get("question_id", "").rsplit("/", 1)[-1] for q in requests] == ["spend:1"],
        requests,
    )
    code, _ = m1b_step(r, "data_agent", variant, "answer", {"CRASH_AT": "model_call:6"})
    if r.stub:
        return r.finish()
    r.check("just resume was killed mid-investigation", code == 9, code)
    code, res = m1b_step(r, "data_agent", variant, "resume")
    if r.stub or not r.check("resume exit 0", code == 0, code) or res is None:
        return r.finish()
    resumed = res.get("status") or {}
    r.check(
        "the same run resumed",
        resumed.get("run_id") == (started.get("status") or {}).get("run_id"),
        resumed.get("run_id"),
    )
    result = resumed.get("result") or {}
    r.check("the run is done", result.get("status") == "done", result)
    answer = json.dumps(result.get("answer"))
    r.check(
        "the answer names the planted slice", res["planted_slice"] in answer, answer
    )
    r.check(
        "the answer cites its numbers",
        "[q:" in answer,
        result,
    )
    return r.finish()


def real_data_journey(run_id, variant, opts):
    r = Run(run_id, f"real-data-{variant}")
    spec = "tests/spec/test_r1_real_data.py"
    contract = "tests/contract/test_r1_contracts.py"
    code, _ = r.step(
        "destination-policy",
        [
            "just",
            "test",
            "-v",
            f"{spec}::test_R1_S1_real_data_is_opt_in_and_approved_destinations_work",
            f"{spec}::test_R1_S2_unlisted_destination_is_refused_and_audited",
        ],
    )
    r.check(
        "R1-S1/S2: listed traffic arrives and refused traffic is audited", code == 0
    )
    code, _ = r.step(
        "file-audit",
        ["just", "test", "-v", f"{contract}::test_R1_C3_file_audit_sink_contract"],
    )
    r.check("R1-C3: the file sink preserves the coded event contract", code == 0)
    code, _ = r.step(
        "stand-in-codes",
        [
            "just",
            "test",
            "-v",
            spec,
            "-k",
            "'R1_S3 or R1_S4 or R1_S5 or R1_S6'",
        ],
    )
    r.check(
        "R1-S3–S6: coded boundaries, source lookup and declaration checks", code == 0
    )
    code, _ = r.step(
        "deployment-roles",
        [
            "just",
            "test",
            "-v",
            f"{spec}::test_R1_S7_roles_follow_profile_sign_in",
            f"{spec}::test_R1_S8_automation_uses_service_identity_without_a_shared_key",
        ],
    )
    r.check("R1-S7/S8: both profiles enforce roles and automation signs in", code == 0)
    r.check(
        "R1-C1/C2: TEST_DATABASE_URL is configured",
        bool(os.environ.get("TEST_DATABASE_URL")),
    )
    code, _ = r.step(
        "erasure-retention-eval",
        [
            "just",
            "test",
            "-v",
            spec,
            contract,
            "-k",
            "'R1_S9 or R1_S10 or R1_S11 or R1_C1'",
        ],
    )
    r.check("R1-S9–S11/C1: erasure, retention and masked eval cases", code == 0)
    code, _ = r.step("erasure-crash", ["just", "crash", "-v", "-k", "R1_C2"])
    r.check("R1-C2: receipts survive interruption and restart", code == 0)
    code, _ = r.step(
        "pending-erasure",
        [
            "just",
            "test",
            "-v",
            "tests/unit/test_erasure_recheck.py",
            "tests/unit/test_gcp_profile.py",
            "-k",
            "'R1_S12 or R1_S13 or R1_D2'",
        ],
    )
    r.check(
        "R1-S12/S13/D2: pending receipts, alerts and verified GCP deletion", code == 0
    )
    code, _ = r.step(
        "recheck-crash",
        ["just", "crash", "-v", "-k", "R1_C6"],
    )
    r.check("R1-C5/C6: verified receipts recover on SQLite and Postgres", code == 0)
    code, _ = r.step(
        "deployment-lifecycle",
        ["just", "test", "-v", "tests/spec/test_r1_deployment.py"],
    )
    r.check("R1-D1: both profile lifecycles pass with local stand-ins", code == 0)
    code, _ = r.step(
        "cloud-audit",
        ["just", "test", "-v", f"{contract}::test_R1_C4_cloud_audit_sink_contract"],
    )
    r.check("R1-C4: Cloud Logging preserves the coded event contract", code == 0)
    return r.finish()


JOURNEYS = {
    "loop": (["done", "budget", "model-failure"], simple("loop", check_loop)),
    "human": (["approve", "deny"], simple("human", check_human)),
    "tools": (["mixed", "strikes"], simple("tools", check_tools)),
    "fail-closed": (
        ["make-agent", "registry"],
        simple("fail-closed", check_fail_closed),
    ),
    "ledger": (["irreversible", "idempotent"], ledger),
    "subagents": (["parallel", "stopped", "crash"], subagents),
    "simple": (["plain", "langgraph"], simple("simple", check_simple)),
    "model": (["plain", "langgraph"], simple("model", check_model)),
    "replay": (["plain", "langgraph"], replay),
    "cost": (["plain", "langgraph"], cost),
    "investigation": (["approve"], investigation),
    "postgres": (["langgraph"], postgres),
    "credentials": (["plain", "langgraph"], credentials),
    "tracing": (["sqlite", "postgres"], tracing),
    "fence": (["sqlite", "postgres"], fence),
    "mcp": (["plain", "langgraph"], mcp),
    "coding": (["langgraph"], reference_journey("coding")),
    "recommender": (["langgraph"], reference_journey("recommender")),
    "chat": (["langgraph"], reference_journey("chat")),
    "server": (["sqlite"], server_journey),
    "real-data": (["sqlite-postgres"], real_data_journey),
    "workers": (["postgres"], workers),
    "data_agent": (["langgraph"], data_agent_journey),
}


def mac_mini_journey(run_id, variant, opts):
    r = Run(run_id, f"mac-mini-{variant}")
    if sys.platform != "darwin":
        r.check("launchd requires macOS", False)
    else:
        # Reserve the default ports before launchd exercises real HTTP listeners.
        # On macOS those connections may still be in TIME_WAIT after shutdown.
        code, _ = r.step(
            "profile-regressions",
            ["just", "test", "-v", "tests/unit/test_mac_mini_install.py"],
        )
        r.check("Mac mini ports, health, Doppler setup and Node 22", code == 0)
        code, _ = r.step(
            "service-lifecycle",
            ["just", "test", "-v", "tests/spec/test_f2_deploy.py"],
        )
        r.check("F2-D1 installs, starts and uninstalls both launchd jobs", code == 0)
    return r.finish()


# These journeys need a platform-specific runner and are driven explicitly.
PLATFORM_JOURNEYS = {"mac-mini": (["macos"], mac_mini_journey)}


# ---- commands -------------------------------------------------------------------


def doctor(_):
    checks = []

    def add(label, ok, detail):
        checks.append({"check": label, "ok": bool(ok), "detail": detail})

    add(
        "repo root has prd.md and kernel/",
        (ROOT / "prd.md").exists() and (ROOT / "kernel").is_dir(),
        str(ROOT),
    )
    uv = shutil.which("uv")
    add("uv on PATH", uv, uv)
    if uv:
        code, out, err, _ = run_child(["uv", "sync", "--frozen", "--check"])
        add(
            "venv matches uv.lock (uv sync --frozen --check)",
            code == 0,
            (out + err).strip().splitlines()[-1:],
        )
        code, out, err, _ = run_child(
            py("-c", "import sys; print(sys.version.split()[0])")
        )
        add(
            "python 3.14",
            code == 0 and out.startswith("3.14"),
            out.strip() or err.strip(),
        )
        with tempfile.TemporaryDirectory() as tmp:
            code, out, err, _ = run_child(py(str(DRIVE), "probe", "-", tmp))
        probe = (
            json.loads(out.strip().splitlines()[-1])
            if code == 0 and out.strip()
            else None
        )
        add(
            "public API imports and probes",
            probe is not None,
            probe or err.strip()[-500:],
        )
    existing = next(p for p in (VERIFY_ROOT, *VERIFY_ROOT.parents) if p.exists())
    add("VERIFY_ROOT writable", os.access(existing, os.W_OK), str(VERIFY_ROOT))
    report = {
        "git_branch": git("branch", "--show-current"),
        "git_head": git("rev-parse", "--short", "HEAD"),
        "git_dirty": bool(git("status", "--porcelain")),
        "checks": checks,
    }
    print(json.dumps(report, indent=2))
    return 0 if all(c["ok"] for c in checks) else 3


def list_journeys(_):
    for name, (variants, _) in (JOURNEYS | PLATFORM_JOURNEYS).items():
        print(f"{name}: {', '.join(variants)}")
    return 0


def drive(opts):
    run_id = opts.run_id or time.strftime("%Y%m%dT%H%M%S") + f"-{os.getpid()}"
    names = list(JOURNEYS) if opts.journey == "all" else [opts.journey]
    journeys = JOURNEYS | PLATFORM_JOURNEYS
    if any(n not in journeys for n in names):
        print(f"unknown journey {opts.journey!r}; try: verify.py list", file=sys.stderr)
        return 3
    verdicts = []
    for name in names:
        variants, run = journeys[name]
        for variant in [opts.variant] if opts.variant else variants:
            if variant not in variants:
                print(
                    f"unknown variant {variant!r} for {name}: {variants}",
                    file=sys.stderr,
                )
                return 3
            verdicts.append(run(run_id, variant, opts))
    for v in verdicts:
        bad = [c["check"] for c in v["checks"] if not c["ok"]]
        line = f"{v['outcome'].upper():8} {v['variant']}"
        if v["pending_reason"]:
            line += f"  ({v['pending_reason'][:160]})"
        elif bad:
            line += f"  failed: {'; '.join(bad)}"
        print(line)
    evidence = VERIFY_ROOT / run_id / "evidence"
    print(f"run id: {run_id}\nevidence: {evidence}")
    order = [FAIL, PENDING, PASS]
    worst = min((v["outcome"] for v in verdicts), key=order.index)
    return EXIT[worst]


def cleanup(opts):
    base = VERIFY_ROOT / opts.run_id
    if not base.is_dir():
        print(f"no run {opts.run_id} under {VERIFY_ROOT}", file=sys.stderr)
        return 3
    shutil.rmtree(base / "scratch", ignore_errors=True)
    verdicts = sorted((base / "evidence").rglob("verdict.json"))
    print(
        f"removed {base / 'scratch'}\nevidence kept: {base / 'evidence'} ({len(verdicts)} verdicts)"
    )
    return 0 if verdicts else 1


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor").set_defaults(fn=doctor)
    sub.add_parser("list").set_defaults(fn=list_journeys)
    d = sub.add_parser("drive")
    d.add_argument("journey")
    d.add_argument("--variant")
    d.add_argument("--runtime", choices=["langgraph", "plain"], default="langgraph")
    d.add_argument(
        "--crash", help="CRASH_AT label from tests/support.py, e.g. analyst.query2"
    )
    d.add_argument("--crash-step", choices=["start", "approve"], default="start")
    d.add_argument("--run-id")
    d.set_defaults(fn=drive)
    c = sub.add_parser("cleanup")
    c.add_argument("run_id")
    c.set_defaults(fn=cleanup)
    opts = p.parse_args()
    sys.exit(opts.fn(opts))


if __name__ == "__main__":
    main()
