"""Fix A: each child runs inside its own @task, so its inner calls get their own counter."""
import asyncio, warnings
warnings.filterwarnings("ignore")
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.func import entrypoint, task
from langgraph.types import Command, interrupt

RUNS = []

@task
async def work(tag: str, delay: float) -> str:
    RUNS.append(tag)
    await asyncio.sleep(delay)
    return f"result-of-{tag}"

@task
async def child(name: str, d1: float, d2: float) -> list:
    r1 = await work(f"{name}1", d1)
    r2 = await work(f"{name}2", d2)
    return [r1, r2]

@entrypoint(checkpointer=InMemorySaver())
async def parent(_: str):
    a, b = await asyncio.gather(child("A", 0.3, 0.0), child("B", 0.0, 0.0))
    answer = interrupt("pause")
    return {"A": a, "B": b, "answer": answer}

async def main():
    cfg = {"configurable": {"thread_id": "t"}}
    try:
        async for _ in parent.astream("go", cfg): pass
    except Exception as e:
        print("ERROR:", type(e).__name__, str(e)[:200]); return
    print("first run executed:", RUNS); RUNS.clear()
    out = None
    async for ch in parent.astream(Command(resume="ok"), cfg, stream_mode="values"): out = ch
    print("replay executed   :", RUNS); print("results           :", out)
    ok = out["A"] == ["result-of-A1", "result-of-A2"] and out["B"] == ["result-of-B1", "result-of-B2"]
    print("CORRECT" if ok else "MISMATCH")
asyncio.run(main())
