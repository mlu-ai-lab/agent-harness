"""#181 (S5, ADR 0120): the start keys behind `Idempotency-Key` and webhook
redeliveries, on both backends, and the idempotent start's edges U68 leaves out:
a start that fails frees its key, a claimant that died is taken over, and a
waiter that waits too long gets a 409."""

import asyncio

import pytest

from runtimes.wiring import Backend
from server.runs import Conflict, Invalid
from server.triggers import idempotent_start, request_hash
from tests.support import backends

BOTH = pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)


@pytest.fixture
def keys(tmp_stores):
    return Backend(tmp_stores.database).start_keys


def claim(keys, key="k", *, tenant="acme", request="r1", thread="t1", at=1.0):
    return keys.claim(
        tenant, key, request=request, thread_id=thread, after=0, claimed_at=at
    )


@BOTH
def test_the_first_claim_wins_and_later_ones_read_it(keys):
    assert claim(keys) is None
    held = claim(keys, request="r2", thread="t2", at=2.0)
    assert held is not None
    assert (held.request, held.thread_id, held.run_id) == ("r1", "t1", None)
    keys.settle("acme", "k", "run-1")
    assert keys.get("acme", "k").run_id == "run-1"


@BOTH
def test_keys_are_scoped_by_tenant(keys):
    assert claim(keys, tenant="acme") is None
    assert claim(keys, tenant="globex") is None
    assert keys.get("initech", "k") is None


@BOTH
def test_only_the_claimant_releases_an_unsettled_key(keys):
    claim(keys, at=1.0)
    keys.release("acme", "k", claimed_at=9.0)  # not this claim's
    assert keys.get("acme", "k") is not None
    keys.release("acme", "k", claimed_at=1.0)
    assert keys.get("acme", "k") is None
    claim(keys, at=3.0)
    keys.settle("acme", "k", "run-1")
    keys.release("acme", "k", claimed_at=3.0)  # a settled key stays
    assert keys.get("acme", "k").run_id == "run-1"


@BOTH
def test_a_stale_claim_is_taken_over_once(keys):
    claim(keys, at=1.0)
    assert not keys.take_over("acme", "k", stale_before=1.0, claimed_at=5.0, after=3)
    assert keys.take_over("acme", "k", stale_before=2.0, claimed_at=5.0, after=3)
    assert not keys.take_over("acme", "k", stale_before=2.0, claimed_at=6.0, after=3)
    held = keys.get("acme", "k")
    assert (held.claimed_at, held.after) == (5.0, 3)


def test_the_request_hash_covers_every_field():
    one = request_hash({"agent": "a", "task": "t", "max_cost_usd": None})
    assert one == request_hash({"max_cost_usd": None, "task": "t", "agent": "a"})
    assert one != request_hash({"agent": "a", "task": "t", "max_cost_usd": 1.0})


# ---- the idempotent start ---------------------------------------------------------


class Starts:
    """A start that returns run ids in turn, or raises, after an optional wait."""

    def __init__(self, *, raises=None, hold=None):
        self.calls, self.raises, self.hold = 0, raises, hold

    async def __call__(self, thread_id):
        self.calls += 1
        if self.hold is not None:
            await self.hold.wait()
        if self.raises is not None:
            raise self.raises
        return {"run_id": f"run-{self.calls}", "status": "running"}


def start(keys, starts, *, request="r1", started=None, **options):
    async def status(thread_id, run_id):
        return "done"

    async def found(thread_id, after):
        return started

    async def after(thread_id):
        return 0

    return idempotent_start(
        keys,
        tenant_id="acme",
        key="k",
        request=request,
        thread_id=options.pop("thread", "t1"),
        start=starts,
        status=status,
        started=found,
        after=after,
        **options,
    )


@BOTH
async def test_a_repeat_returns_the_first_run_and_its_thread(keys):
    starts = Starts()
    first = await start(keys, starts)
    again = await start(keys, starts, thread="t2")
    assert first == ("t1", {"run_id": "run-1", "status": "running"})
    assert again == ("t1", {"run_id": "run-1", "status": "done"})
    assert starts.calls == 1
    with pytest.raises(Invalid):
        await start(keys, starts, request="r2")


@BOTH
async def test_a_failed_start_frees_its_key(keys):
    with pytest.raises(Invalid):
        await start(keys, Starts(raises=Invalid("no agent")))
    assert keys.get("acme", "k") is None
    assert (await start(keys, Starts()))[1]["run_id"] == "run-1"


@BOTH
async def test_a_waiter_gets_a_409_when_the_first_start_takes_too_long(keys):
    hold = asyncio.Event()
    starts = Starts(hold=hold)
    first = asyncio.create_task(start(keys, starts))
    while keys.get("acme", "k") is None:
        await asyncio.sleep(0.01)
    with pytest.raises(Conflict):
        await start(keys, starts, wait_s=0.1, poll_s=0.01)
    hold.set()
    assert (await first)[1]["run_id"] == "run-1"
    assert starts.calls == 1


@BOTH
async def test_a_dead_claimants_run_that_started_is_settled_from_the_outbox(keys):
    claim(keys, at=0.0)  # a claimant that died after its run started
    starts = Starts()
    found = await start(keys, starts, started="run-0", stale_s=1)
    assert found == ("t1", {"run_id": "run-0", "status": "done"})
    assert starts.calls == 0
    assert keys.get("acme", "k").run_id == "run-0"


@BOTH
async def test_a_dead_claimants_key_is_taken_over_when_nothing_started(keys):
    claim(keys, at=0.0)  # a claimant that died before its run started
    starts = Starts()
    found = await start(keys, starts, stale_s=1)
    assert found[1]["run_id"] == "run-1"
    assert starts.calls == 1
    assert keys.get("acme", "k").run_id == "run-1"
