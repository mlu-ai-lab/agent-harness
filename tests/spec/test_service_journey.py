"""A2 (M2a, #179): the M2a journey over HTTP only (S1–S3, K10, ADR 0081).

`fake_oidc` tokens and the journey scenario (tests/server_app.py) in process:
alice starts a run and streams it; while its `hold` tool runs she sends a steer,
which the next model call sees; the run pauses for `publish`, she answers it and
the run finishes. A second run is cancelled mid-tool-batch. Every step is an
HTTP request; the stream holds every event once, also after a dropped
connection.
"""

import asyncio

from tests.server import Gate
from tests.server_app import STEER, journey_harness, seen
from tests.support import check_stream, stub_xfail


class Gates:
    """A fresh gate for each run's `hold` call."""

    def __init__(self):
        self.current = Gate()

    async def hold(self):
        await self.current.hold()


@stub_xfail("#179")
async def test_A2_the_m2a_journey_over_http(api_client, tmp_path):
    gates = Gates()
    folder = tmp_path / "journey"
    api = await api_client(harness=journey_harness(folder, hold=gates.hold))
    alice = api.client("alice", "acme")

    # Start and stream, dropping the connection once.
    thread, run, _ = await api.start(alice, "lead", "Publish the signups report")
    await asyncio.wait_for(gates.current.entered.wait(), 30)
    steered = await alice.post(
        f"/threads/{thread}/runs/{run}/input", json={"message": STEER, "kind": "steer"}
    )
    assert steered.status_code == 200, steered.text
    gates.current.open()
    await api.wait(alice, thread, run, "paused")
    first = await api.stream(alice, thread, run)
    kept = first[: len(first) // 2]
    rest = await api.stream(alice, thread, run, last_event_id=kept[-1].id)
    assert kept + rest == first

    # The steer reached the next model call, and none before it.
    shown = {tuple(entry["path"]): entry["text"] for entry in seen(folder)}
    assert STEER not in shown[("llm:0",)] and STEER not in shown[("llm:1",)]
    assert shown[("llm:2",)].count(STEER) == 1

    # Answer the approval: the paused run resumes and finishes.
    [interrupt] = first[-1].data["outcome"]["interrupts"]
    assert interrupt["metadata"]["tool"] == "publish"
    answer = {"approved": True, "args_hash": interrupt["metadata"]["args_hash"]}
    resumed = await alice.post(
        f"/threads/{thread}/runs/{run}/resume",
        json={"answers": {interrupt["id"]: answer}},
    )
    assert resumed.status_code == 200, resumed.text
    done = await api.wait(alice, thread, run, "done", "stopped", "failed")
    assert done["status"] == "done"
    whole = await api.stream(alice, thread, run)
    assert whole[: len(first)] == first
    assert len({e.id for e in whole}) == len(whole)
    check_stream([e.data for e in whole], finished=2)

    # A second run, cancelled while its tool batch runs: the tool finishes, no
    # model call follows, and the run ends stopped.
    gates.current = Gate()
    calls_before = len(seen(folder))
    other, second, _ = await api.start(alice, "lead", "Publish again")
    await asyncio.wait_for(gates.current.entered.wait(), 30)
    cancelled = await alice.post(f"/threads/{other}/runs/{second}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    gates.current.open()
    stopped = await api.wait(alice, other, second, "done", "stopped", "failed")
    assert stopped["status"] == "stopped"
    assert len(seen(folder)) == calls_before + 2, "llm:0 and llm:1 only"
    events = await api.stream(alice, other, second)
    starts = {e.data["toolCallId"] for e in events if e.event == "TOOL_CALL_START"}
    results = {e.data["toolCallId"] for e in events if e.event == "TOOL_CALL_RESULT"}
    assert starts == results, "the held tool finished"
    assert events[-1].event == "RUN_FINISHED"

    # Both runs are listed under their own threads, as alice's.
    assert [r["run_id"] for r in await api.runs(alice, thread)] == [run]
    assert [r["run_id"] for r in await api.runs(alice, other)] == [second]
