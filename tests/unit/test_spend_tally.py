"""The spend tally behind `Paused.usage` (ADR 0065, ADR 0067)."""

from decimal import Decimal

from kernel.effects import Usage
from kernel.subagents import Tally

CALL = Usage(input=10, output=1, cost_usd=Decimal("0.01"))


def test_a_finished_child_replaces_what_its_own_steps_added():
    tally = Tally()
    tally.add(("llm:0",), CALL)
    tally.add(("agent:0.0", "llm:0"), CALL)
    tally.add(("agent:0.0", "agent:0.0", "llm:0"), CALL)
    assert tally.usage == CALL + CALL + CALL
    # The child's AgentResult.usage covers its whole subtree, counted once.
    tally.add(("agent:0.0",), CALL + CALL)
    assert tally.usage == CALL + CALL + CALL


def test_a_sibling_whose_path_shares_a_prefix_is_kept():
    tally = Tally()
    tally.add(("agent:0.10", "llm:0"), CALL)
    tally.add(("agent:0.1",), CALL)
    assert tally.usage == CALL + CALL


def test_adding_the_same_result_twice_counts_it_once():
    tally = Tally()
    tally.add(("llm:0",), CALL)
    tally.add(("llm:0",), CALL)
    assert tally.usage == CALL
