"""Ticket #33: examples/counter runs a Python and a markdown sub-agent on both runtimes."""

import pytest

from examples.counter.demo import RuleCounter, run

LEAD = ["llm:0", "llm:1"]
COUNTERS = {
    "RuleCounter": (
        RuleCounter,
        "Counter said: [rule-based counter] 4 words",
        ["agent:0.0", "agent:0.0/tool:0.0"],
    ),
    "counter.md": (
        lambda: None,
        "Counter said: [LLM counter] 4 words",
        ["agent:0.0", "agent:0.0/llm:0", "agent:0.0/llm:1", "agent:0.0/tool:0.0"],
    ),
}


@pytest.mark.parametrize("runtime", ["plain", "langgraph"])
@pytest.mark.parametrize("counter", list(COUNTERS))
async def test_the_lead_delegates_to_either_counter(tmp_path, runtime, counter):
    make, answer, paths = COUNTERS[counter]
    got, steps = await run(make(), runtime, tmp_path)
    assert got == answer
    assert steps == sorted([*LEAD, *paths])
