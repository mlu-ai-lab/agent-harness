"""One process of the acceptance scenario on LangGraph + SQLite checkpointer.

Usage: python -m step7.acceptance <folder> start|resume|approve|approve-tampered
Each invocation is a fresh process: nothing survives except the SQLite files.
Set CRASH_AT=<label> to hard-kill the process at that point (see impl/world.py).
"""
import asyncio
import json
import os
import sys
import warnings

warnings.filterwarnings("ignore")
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from step7.adapters.langgraph_runtime import build_langgraph
from step7.impl.approval_store import ApprovalStore
from step7.impl.ledger import Ledger, LedgeredTools
from step7.impl.world import ALL_SPECS, ScenarioTools, ScriptedModel, World, build_registry

TASK = "Signups dropped 18% yesterday. Find out why and fix it."


async def main(folder, mode):
    world = World(folder)
    tools = LedgeredTools(ScenarioTools(world), ALL_SPECS, Ledger(os.path.join(folder, "ledger.db")), world.log)
    approvals = ApprovalStore(os.path.join(folder, "approvals.db"), "investigation-1")
    async with AsyncSqliteSaver.from_conn_string(os.path.join(folder, "checkpoints.db")) as saver:
        run = build_langgraph("investigator", build_registry(), ScriptedModel(world), tools, saver)
        cfg = {"configurable": {"thread_id": "investigation-1"}}
        world.log(f"--- process {mode} ---")

        if mode == "start":
            inp = TASK
        elif mode == "resume":
            inp = None
        else:                                   # the approver answers exactly the request they were shown
            req = (await run.aget_state(cfg)).interrupts[0].value
            h = req["args_hash"] if mode == "approve" else "0000000000000000"   # tampered = other args
            decision = {"approved": True, "args_hash": h, "approver": "mi.lu"}
            approvals.record(req, decision)                                    # durable BEFORE resuming
            inp = Command(resume=decision)

        while True:
            async for _ in run.astream(inp, cfg):
                pass
            st = await run.aget_state(cfg)
            known = approvals.match(st.interrupts[0].value) if st.interrupts else None
            if not known:
                break
            world.log("host: approval reused from store")        # same call, same args, not expired
            inp = Command(resume=known)

        print(json.dumps({"mode": mode, "done": not st.next, "result": st.values if not st.next else None,
                          "interrupts": [i.value for i in st.interrupts]}))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
