"""U67 (M2b, #56): version-tagged workers, and a paused run moved by a fork (S7, S8, K9).

Workers from `worker_pool` serve tests/workers_scenario.py's `versions` agents
on one Postgres schema. A deploy is played out by hand: the v1 worker stops,
runs go on being queued, a v2 worker starts and a v1 worker drains. A run's
code version is the one that queued it (`submit(code_version=...)`), and the
pool's claim log says which worker, of which version, ran what. `just fork`
runs in this process as the new code (HARNESS_CODE_VERSION=v2), with
HARNESS_DATABASE naming the pool's database (ADR 0099).
"""

import json

import pytest

from server.worker import NoWorker
from tests.support import ExecutionLog, stub_xfail
from tests.workers import approvals
from tests.workers_scenario import (
    COUNTER_ANSWER,
    GATED_ANSWER,
    SLOW_ANSWER,
    VersionsModel,
)


def claimed(pool, worker):
    return [c["thread_id"] for c in pool.claims() if c["worker"] == worker]


@stub_xfail("#56")
async def test_U67_old_and_new_code_side_by_side(worker_pool, monkeypatch, capsys):
    from agents.cli import fork

    pool = worker_pool
    # Before the deploy: a v1 run pauses for approval, and holds no lease.
    pool.start("v1-old", scenario="versions", code_version="v1")
    gated = await pool.submit("gated", "gated", "Publish", scenario="versions")
    paused = pool.wait_status("gated", "paused")
    assert paused["run_id"] == gated
    pool.processes["v1-old"].terminate()
    pool.wait_exit("v1-old")

    # The deploy: v1 runs queued before it, a v2 run queued after it.
    slow = await pool.submit("slow", "slow", "Wait", scenario="versions")
    count = await pool.submit("count", "counter", "Count", scenario="versions")
    new = await pool.submit(
        "new", "counter", "Count", scenario="versions", code_version="v2"
    )
    pool.start("v2", scenario="versions", code_version="v2")
    done_new = pool.wait_status("new", "done")
    assert (done_new["run_id"], done_new["result"]["answer"]) == (new, COUNTER_ANSWER)
    pool.start("v1-drain", scenario="versions", code_version="v1", drain=True)
    pool.wait(lambda: pool.executions()["tool wait_for:slow"] >= 1, "the slow run runs")
    assert pool.exit_code("v1-drain") is None  # still running its v1 run
    pool.open_gate("slow")
    assert pool.wait_status("slow", "done")["result"]["answer"] == SLOW_ANSWER
    assert pool.wait_status("count", "done")["result"]["answer"] == COUNTER_ANSWER
    assert pool.wait_exit("v1-drain") == 0  # drained: nothing of v1 left to run
    assert pool.events("stopped", worker="v1-drain")

    assert claimed(pool, "v2") == ["new"]  # never a run stamped v1
    assert sorted(claimed(pool, "v1-drain")) == ["count", "slow"]  # nothing else
    assert claimed(pool, "v1-old") == ["gated"]
    runs = {c["thread_id"]: c["run_id"] for c in pool.claims()}
    assert runs == {"gated": gated, "slow": slow, "count": count, "new": new}

    # No v1 worker is left: an answer to the paused v1 run is refused.
    with pytest.raises(NoWorker, match="just fork"):
        await pool.answer("gated", approvals(paused), scenario="versions")
    assert claimed(pool, "v2") == ["new"]

    # `just fork --from <last step>` moves it to v2, where it finishes.
    monkeypatch.chdir(pool.root)  # ./agents: the same agent files
    monkeypatch.setenv("HARNESS_DATABASE", pool.database)
    monkeypatch.setenv("HARNESS_CODE_VERSION", "v2")
    model = VersionsModel({}, ExecutionLog(pool.root / "executions.log"))
    argv = ["gated", "--from", "1", "--json", "--runtime", "langgraph"]
    code = fork([*argv, "--tools", "tests.workers_scenario"], model=model)
    forked = json.loads(capsys.readouterr().out)
    assert (code, forked["status"]) == (2, "paused")  # its approval is asked again
    assert forked["thread_id"] != "gated" and forked["run_id"] != gated
    assert model.requests == []  # turn 1 (the model call) came from the saved step
    thread = forked["thread_id"]
    await pool.answer(thread, approvals(forked), scenario="versions")
    done = pool.wait_status(thread, "done")
    assert (done["run_id"], done["result"]["answer"]) == (
        forked["run_id"],
        GATED_ANSWER,
    )
    assert claimed(pool, "v2") == ["new", thread]  # stamped v2
    counts = pool.executions()
    assert counts["llm publish /llm:0"] == 1  # no repeated model or tool call
    assert counts["llm publish /llm:1"] == 1
    assert counts["tool publish"] == 1
