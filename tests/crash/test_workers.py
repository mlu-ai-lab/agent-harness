"""X7 (#53) and X19 (#56): a worker dies, or stalls, while it holds a run (S7).

Every worker is a real process from `worker_pool` on one Postgres schema, and
the lease table reads `fake_clock`, so a dead worker's lease expires when the
test moves the clock on. Kills come from `CRASH_AT` labels in test doubles
(`os._exit(9)`); a stalled holder is a process frozen with SIGSTOP past its
lease and thawed after the takeover. The pool's log (`<root>/pool.jsonl`)
says who claimed what, with which token, by the shared clock.
"""

import asyncio
import time

import pytest

from contract.sandbox import sandbox_name
from tests.blocks import FakeSandboxBackend
from tests.contract.test_stores import rows
from tests.scenario import ANSWER, TASK
from tests.support import FakeService, read_spans, stub_xfail
from tests.workers import approvals
from tests.workers_scenario import COUNTER_ANSWER, SANDBOX_ANSWER, SLOW_ANSWER

TTL = 15.0
QUIET_S = 1.0  # long enough for an idle worker to claim, were the lease free


def one_holder_at_a_time(pool, thread_id):
    """No claim of the thread by another worker before the holder's lease, as
    last claimed or renewed by the shared clock, expired; tokens only grow."""
    held = [e for e in pool.events() if e.get("thread_id") == thread_id]
    holder, expires, token = None, float("-inf"), 0
    for event in held:
        if event["event"] == "claimed":
            if holder is not None and event["worker"] != holder:
                assert event["clock"] >= expires, (holder, event)
            assert event["token"] > token, event
            holder, expires, token = (
                event["worker"],
                event["expires_at"],
                event["token"],
            )
        elif event["event"] == "renewed" and event["worker"] == holder:
            expires = event["expires_at"]
        elif event["event"] == "released" and event["worker"] == holder:
            holder, expires = None, float("-inf")


def took_over(pool, thread_id, dead, idle):
    """`idle` claims nothing while `dead`'s lease lasts, then takes the run with a
    higher token once the clock passes it; returns (dead's claim, idle's claim)."""
    [lost] = pool.claims(thread_id)
    assert lost["worker"] == dead
    time.sleep(QUIET_S)
    assert [c["worker"] for c in pool.claims(thread_id)] == [dead]  # not yet expired
    pool.clock.advance(TTL + 1)
    taken = pool.wait(
        lambda: [c for c in pool.claims(thread_id) if c["worker"] == idle],
        f"{idle} takes {thread_id} over",
    )[0]
    assert taken["token"] > lost["token"]
    assert taken["run_id"] == lost["run_id"]
    assert taken["clock"] >= lost["expires_at"]
    return lost, taken


@stub_xfail("#53")
async def test_X7_a_worker_killed_during_a_tool_batch_is_replaced(worker_pool):
    pool = worker_pool
    pool.start("w1", crash="analyst.query2", ttl_s=TTL)
    run_id = await pool.submit("inv", "investigator", TASK, scenario="investigation")
    pool.wait(lambda: pool.claims("inv"), "w1 claims the run")
    pool.start("w2", ttl_s=TTL)  # idle: nothing else is queued
    assert pool.wait_exit("w1") == 9  # killed inside the analyst's second query
    _, taken = took_over(pool, "inv", "w1", "w2")
    assert taken["run_id"] == run_id
    paused = pool.wait_status("inv", "paused")  # X0's approval, asked by w2
    assert paused["run_id"] == run_id
    await pool.answer("inv", approvals(paused), scenario="investigation")
    done = pool.wait_status("inv", "done")
    assert done["run_id"] == run_id
    assert done["result"]["answer"] == ANSWER  # X0's result
    # Nothing finished re-runs: only the query in flight at the kill repeats (X1).
    counts = pool.executions()
    assert counts["tool query_metrics:country"] == 2
    assert all(n == 1 for k, n in counts.items() if k != "tool query_metrics:country")
    service = FakeService(pool.root / "service.sqlite")
    assert len(service.actions()) == len(service.calls()) == 1
    assert {c["worker"] for c in pool.claims("inv")} == {"w1", "w2"}
    one_holder_at_a_time(pool, "inv")
    spans = read_spans(pool.root / "spans-w1.jsonl") + read_spans(
        pool.root / "spans-w2.jsonl"
    )
    assert read_spans(pool.root / "spans-w1.jsonl")
    assert read_spans(pool.root / "spans-w2.jsonl")
    assert len({s["trace_id"] for s in spans}) == 1  # one trace across both workers


@stub_xfail("#53")
@pytest.mark.parametrize("sandbox", ["reattached", "rebuilt"])
async def test_X7_a_worker_killed_during_a_contained_command_is_replaced(
    worker_pool, sandbox
):
    pool = worker_pool
    pool.start("w1", scenario="sandbox", crash="sandbox:echo three", ttl_s=TTL)
    run_id = await pool.submit("box", "runner", "Run three", scenario="sandbox")
    pool.wait(lambda: pool.claims("box"), "w1 claims the run")
    pool.start("w2", scenario="sandbox", ttl_s=TTL)
    assert pool.wait_exit("w1") == 9  # killed during its third contained command
    backend = FakeSandboxBackend(pool.root / "sandboxes")
    name = sandbox_name("box", run_id)
    assert backend.names() == [name]  # left running, as a container would be
    if sandbox == "rebuilt":
        backend.lose(name)  # gone while nobody held the run
    took_over(pool, "box", "w1", "w2")
    done = pool.wait_status("box", "done")
    assert (done["run_id"], done["result"]["answer"]) == (run_id, SANDBOX_ANSWER)
    history = [command for _, command in backend.history()]
    if sandbox == "reattached":  # option D: attach by name first
        assert backend.created(name) == 1
        assert history == ["echo one", "echo two", "echo three"]
    else:  # else a fresh sandbox, with the saved commands replayed in finish order
        assert backend.created(name) == 2
        assert history == ["echo one", "echo two", "echo three", "echo one", "echo two"]
    llm = {k: n for k, n in pool.executions().items() if k.startswith("llm ")}
    assert llm and set(llm.values()) == {1}  # no model call ran twice
    one_holder_at_a_time(pool, "box")


@stub_xfail("#53")
async def test_X7_a_stalled_holder_writes_nothing_after_the_takeover(worker_pool):
    pool = worker_pool
    pool.start("w1", scenario="versions", ttl_s=TTL)
    run_id = await pool.submit("slow", "slow", "Wait", scenario="versions")
    pool.wait(lambda: pool.executions()["tool wait_for:slow"] >= 1, "w1 waits")
    pool.freeze("w1")  # alive, holding the run, renewing nothing
    pool.start("w2", scenario="versions", ttl_s=TTL)
    took_over(pool, "slow", "w1", "w2")
    pool.wait(lambda: pool.executions()["tool wait_for:slow"] == 2, "w2 waits")
    pool.open_gate("slow")
    done = pool.wait_status("slow", "done")
    assert (done["run_id"], done["result"]["answer"]) == (run_id, SLOW_ANSWER)
    snapshot = rows(pool.database)
    pool.thaw("w1")  # its tool returns now, under the old fence
    stale = pool.wait(lambda: pool.events("stale", worker="w1"), "w1's StaleFence")
    assert stale
    await asyncio.sleep(QUIET_S)
    assert rows(pool.database) == snapshot  # no store, checkpoint or lease changed
    assert not pool.events("status", worker="w1")  # w1 finished nothing
    assert pool.executions()["llm wait_for /llm:1"] == 1
    one_holder_at_a_time(pool, "slow")


@stub_xfail("#56")
async def test_X19_a_draining_worker_killed_mid_run_is_replaced_by_its_own_version(
    worker_pool,
):
    pool = worker_pool
    pool.start("v1a", scenario="versions", drain=True, crash="tool:step:b", ttl_s=TTL)
    run_id = await pool.submit("count", "counter", "Count", scenario="versions")
    pool.wait(lambda: pool.claims("count"), "v1a claims the run")
    pool.start("v1b", scenario="versions", code_version="v1", ttl_s=TTL)
    pool.start("v2a", scenario="versions", code_version="v2", ttl_s=TTL)
    assert pool.wait_exit("v1a") == 9  # killed in its second step
    took_over(pool, "count", "v1a", "v1b")
    done = pool.wait_status("count", "done")
    assert (done["run_id"], done["result"]["answer"]) == (run_id, COUNTER_ANSWER)
    await asyncio.sleep(QUIET_S)
    assert [c["worker"] for c in pool.claims("count")] == ["v1a", "v1b"]
    assert not pool.events("claimed", worker="v2a")  # before the kill, after it, now
    counts = pool.executions()
    assert counts["tool step:a"] == 1
    assert counts["tool step:b"] == 2  # only the step in flight repeats
    llm = {k: n for k, n in counts.items() if k.startswith("llm ")}
    assert set(llm.values()) == {1}  # the uninterrupted run's calls, once each
    one_holder_at_a_time(pool, "count")
