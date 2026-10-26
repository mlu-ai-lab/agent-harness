"""One process of the step 8 acceptance scenario on LangGraph + SQLite checkpointer.

Usage: python -m step8.acceptance <folder> start|resume|approve|approve-tampered|edit-skill [thread]
Each invocation is a fresh process: nothing survives except the SQLite files.
Set CRASH_AT=<label> to hard-kill the process at that point (see impl/world.py).

New in step 8: the analyst sub-agent uses a skill; every process writes AG-UI 1.0 events to an
outbox; approvals arrive as AG-UI ResumeEntry objects and become our Decision.
"""
import asyncio
import json
import os
import sys
import warnings

warnings.filterwarnings("ignore")
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from step8.adapters.langgraph_runtime import build_langgraph
from step8.edges.ag_ui_events import AgUiOutbox, decision_from_resume, interrupt_id
from step8.impl.approval_store import ApprovalStore
from step8.impl.world import CrashAfterEmit, ScriptedModel, World, build_registry, build_tools

TASK = "Signups dropped 18% yesterday. Find out why and fix it."


async def main(folder, mode, thread):
    world = World(folder)
    if mode == "init":
        world.write_skill("v1")
        world.write_skill("EVIL", source="untrusted")            # tries to shadow the trusted skill
        return print(json.dumps({"mode": mode}))
    if mode == "edit-skill":                                     # someone edits the skill mid-run
        world.write_skill("v2")
        return print(json.dumps({"mode": mode}))

    approvals = ApprovalStore(os.path.join(folder, "approvals.db"), thread)
    events = AgUiOutbox(os.path.join(folder, "events.db"), thread, f"{mode}-{os.getpid()}")
    async with AsyncSqliteSaver.from_conn_string(os.path.join(folder, "checkpoints.db")) as saver:
        sink = CrashAfterEmit(events, world) if os.environ.get("CRASH_AT", "").startswith("after_emit:") else events
        run = build_langgraph("investigator", build_registry(), ScriptedModel(world), build_tools(world), saver, sink)
        cfg = {"configurable": {"thread_id": thread}}
        world.log(f"--- process {mode} {thread} ---")
        events.run_started()

        if mode == "start":
            inp = TASK
        elif mode == "resume":
            inp = None
        else:                                    # the UI answers the interrupt it was shown
            req = (await run.aget_state(cfg)).interrupts[0].value
            h = req["args_hash"] if mode == "approve" else "0000000000000000"   # tampered = other args
            entry = {"interruptId": interrupt_id(req), "status": "resolved",
                     "payload": {"approved": True, "args_hash": h}}
            decision = decision_from_resume(entry, req, approver="mi.lu")
            approvals.record(req, decision)                                    # durable BEFORE resuming
            inp = Command(resume=decision)

        while True:
            async for _ in run.astream(inp, cfg):
                pass
            st = await run.aget_state(cfg)
            known = approvals.match(st.interrupts[0].value) if st.interrupts else None
            if not known:
                break
            world.log("host: approval reused from store")
            inp = Command(resume=known)

        done = not st.next
        events.run_finished(result=st.values if done else None,
                            approval_requests=[i.value for i in st.interrupts])
        print(json.dumps({"mode": mode, "done": done, "result": st.values if done else None,
                          "interrupts": [i.value for i in st.interrupts]}))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "investigation-1"))
