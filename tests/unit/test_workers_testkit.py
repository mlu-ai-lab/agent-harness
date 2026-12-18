"""The M2b kit proves itself: `fake_clock`, `worker_pool`'s log reading and stub
propagation, the versions scenario's model, and the webhook signer."""

import json
import time

import pytest

from kernel.ports import ModelRequest
from tests.webhooks_kit import PUBLISHED, headers, sign
from tests.workers import FakeClock, WorkerPool
from tests.workers_scenario import VersionsModel


def test_fake_clock_starts_at_the_real_time_and_moves_only_when_told(tmp_path):
    before = time.time()
    clock = FakeClock(tmp_path / "clock")
    assert before <= clock() <= time.time()
    start = clock()
    time.sleep(0.01)
    assert clock() == start  # it never moves by itself
    assert clock.advance(15) == start + 15
    assert clock.days(2) == start + 15 + 2 * 86400


def test_fake_clock_is_one_clock_across_readers(tmp_path):
    clock = FakeClock(tmp_path / "clock", start=1000.0)
    other = FakeClock(tmp_path / "clock")  # as a worker process opens it
    assert other() == 1000.0
    clock.advance(5)
    assert other() == 1005.0
    assert not list(tmp_path.glob("*.next"))  # written whole, then renamed


def pool_with(tmp_path, *events):
    pool = WorkerPool(
        tmp_path / "pool", "postgresql://unused", FakeClock(tmp_path / "pool" / "clock")
    )
    with (pool.root / "pool.jsonl").open("w") as log:
        for event in events:
            log.write(json.dumps(event) + "\n")
    return pool


def test_pool_reads_claims_and_statuses_from_its_log(tmp_path):
    claim = {
        "event": "claimed",
        "worker": "w1",
        "thread_id": "t",
        "run_id": "r",
        "token": 3,
    }
    paused = {
        "event": "status",
        "worker": "w1",
        "thread_id": "t",
        "token": 3,
        "status": {"requests": [{}]},
    }
    done = {
        "event": "status",
        "worker": "w2",
        "thread_id": "t",
        "token": 4,
        "status": {"run_id": "r", "result": {"status": "done"}},
    }
    second_claim = claim | {"worker": "w2", "token": 4}
    pool = pool_with(
        tmp_path,
        claim,
        claim | {"event": "released"},
        paused,
        second_claim,
        done,
        second_claim | {"event": "released"},
    )
    assert [c["worker"] for c in pool.claims("t")] == ["w1", "w2"]
    assert pool.claims("other") == []
    assert pool.claim_counts() == {("r", "w1"): 1, ("r", "w2"): 1}
    assert pool.wait_status("t", "paused") == paused["status"]
    assert pool.wait_status("t", "done") == done["status"]


def test_pool_waits_for_the_release_of_the_lease_that_produced_the_status(tmp_path):
    done = {
        "event": "status",
        "worker": "w1",
        "thread_id": "t",
        "token": 4,
        "status": {"run_id": "r", "result": {"status": "done"}},
    }
    release = {
        "event": "released",
        "worker": "w1",
        "thread_id": "t",
        "run_id": "r",
        "token": 4,
    }
    pool = pool_with(tmp_path, release | {"token": 3}, done)
    with pytest.raises(TimeoutError, match="t done"):
        pool.wait_status("t", "done", timeout=0)

    with (pool.root / "pool.jsonl").open("a") as log:
        log.write(json.dumps(release) + "\n")
    assert pool.wait_status("t", "done", timeout=0) == done["status"]


def test_pool_raises_a_workers_stub_and_times_out_otherwise(tmp_path):
    pool = pool_with(tmp_path)
    with pytest.raises(TimeoutError, match="nothing"):
        pool.wait(lambda: None, "nothing", timeout=0.2)
    with pytest.raises(TimeoutError):  # a count of 0 is not found yet
        pool.wait(lambda: 0, "a count above 0", timeout=0.2)
    assert pool.wait(lambda: 2, "a count above 0") == 2
    with (pool.root / "pool.jsonl").open("a") as log:
        log.write(json.dumps({"event": "stub", "message": "#53: Worker.serve"}) + "\n")
    with pytest.raises(NotImplementedError, match="#53"):
        pool.wait(lambda: None, "anything")


def test_a_worker_process_serves_or_reports_the_stub_it_hits(worker_pool):
    """A real worker process on Postgres: until #53 lands, `Worker.serve` is a
    stub, and the test sees its NotImplementedError; after, the worker serves."""
    try:
        worker_pool.start("w1", scenario="versions")
        worker_pool.wait(lambda: None, "the worker's stub", timeout=5)
    except NotImplementedError as error:
        assert "#53" in str(error)
        assert worker_pool.processes["w1"].wait(30) == 0  # it stopped cleanly
    except TimeoutError:
        assert worker_pool.exit_code("w1") is None  # serving, with nothing queued
    assert worker_pool.events("serving", worker="w1")


async def test_the_versions_model_scripts_each_agent_by_its_tools(tmp_path):
    from kernel.effects import ToolSpec
    from tests.support import ExecutionLog

    model = VersionsModel({}, ExecutionLog(tmp_path / "executions.log"))

    def request(tool, path):
        spec = ToolSpec(name=tool, description=tool, input_schema={"type": "object"})
        return ModelRequest(path=path, messages=[], tools=[spec])

    counted = await model.complete(request("step", ("llm:0",)))
    gated = await model.complete(request("publish", ("llm:0",)))
    assert counted.message["parts"][0]["name"] == "step"
    assert gated.message["parts"][0]["name"] == "publish"
    assert model.log.counts() == {"llm step /llm:0": 1, "llm publish /llm:0": 1}


def test_the_signer_reproduces_the_standard_webhooks_example():
    secret, message_id, timestamp, body, signature = PUBLISHED
    assert sign(secret, message_id, timestamp, body) == signature
    given = headers(secret, message_id, timestamp, body)
    assert given == {
        "webhook-id": message_id,
        "webhook-timestamp": str(timestamp),
        "webhook-signature": signature,
    }
