"""Kill the process mid-child; resume in a new process. Usage: probe_crash.py <db> <mode: crash|resume|approve>"""
import asyncio, os, sys, warnings
warnings.filterwarnings("ignore")
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.func import entrypoint, task
from langgraph.types import Command, interrupt

DB, MODE = sys.argv[1], sys.argv[2]
LOG = DB + ".executions"

def log(tag):
    with open(LOG, "a") as f: f.write(tag + "\n")

@task
async def work(tag: str, delay: float) -> str:
    await asyncio.sleep(delay)
    if tag == "A2" and MODE == "crash":
        log("A2-started-then-CRASH"); os._exit(9)          # hard kill: no cleanup, no checkpoint
    log(tag)
    return f"result-of-{tag}"

@task
async def child(name: str, d1: float, d2: float) -> list:
    r1 = await work(f"{name}1", d1)
    if name == "B":
        ans = interrupt({"approve": "B wants to do something irreversible"})   # approval inside a child
        r1 = f"{r1}+approved:{ans}"
    r2 = await work(f"{name}2", d2)
    return [r1, r2]

async def main():
    async with AsyncSqliteSaver.from_conn_string(DB) as saver:
        @entrypoint(checkpointer=saver)
        async def parent(_: str):
            a, b = await asyncio.gather(child("A", 0.0, 0.5), child("B", 0.1, 0.0))
            return {"A": a, "B": b}
        cfg = {"configurable": {"thread_id": "t1"}}
        if MODE == "crash":
            async for _ in parent.astream("go", cfg): pass
        elif MODE == "resume":                       # continue after the crash
            async for _ in parent.astream(None, cfg): pass
        elif MODE == "approve":
            async for _ in parent.astream(Command(resume="yes"), cfg): pass
        st = await parent.aget_state(cfg)
        print(f"[{MODE}] next={st.next} interrupts={[i.value for i in st.interrupts]} values={st.values}")
asyncio.run(main())
