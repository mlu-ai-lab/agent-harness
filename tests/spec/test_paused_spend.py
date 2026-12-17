"""U47 (#146, ADR 0065): a paused run reports what it has spent so far (K11, D2).

The scenario is tests/spend_scenario.py: a lead's call, then two parallel
children, `fast` (two calls, finishes) and `gated` (one call, then asks).
"""

from decimal import Decimal

from kernel.ports import Finished, Paused
from tests.spend_scenario import (
    CALL,
    TASK,
    THREAD,
    UNPRICED,
    approvals,
    build,
    calls,
)


async def start(root, **options):
    cap = options.pop("max_cost_usd", None)
    host = build(root, **options)
    return host, await host.start(THREAD, "lead", TASK, max_cost_usd=cap)


async def test_U47_paused_usage_sums_every_saved_result(tmp_path):
    _, paused = await start(tmp_path)
    assert isinstance(paused, Paused)
    # The lead's call, the finished child's AgentResult.usage (two calls) and the
    # paused child's call: tokens and cost both.
    assert paused.usage == calls(1) + calls(2) + calls(1)
    assert paused.usage.input == 4 * CALL.input
    assert paused.usage.cost_usd == Decimal("0.0404")  # 4 calls at 0.0101


async def test_U47_the_finished_run_adds_only_the_calls_after_the_pause(tmp_path):
    host, paused = await start(tmp_path)
    done = await host.resume(THREAD, approvals(paused))
    assert isinstance(done, Finished)
    # After the pause: the paused child's answer, then the lead's.
    assert done.result.usage == paused.usage + calls(2)
    assert done.result.usage == calls(6)


async def test_U47_a_second_pause_reports_the_whole_run_so_far(tmp_path):
    host, first = await start(tmp_path, asks=2)
    assert first.usage == calls(4)
    second = await host.resume(THREAD, approvals(first))
    assert isinstance(second, Paused)
    # The whole run so far, not the first pause's figure added again.
    assert second.usage == calls(5)
    done = await host.resume(THREAD, approvals(second))
    assert isinstance(done, Finished)
    assert done.result.usage == second.usage + calls(2)


async def test_U47_a_model_with_no_price_gives_no_cost(tmp_path):
    _, paused = await start(tmp_path, usage=UNPRICED)
    assert isinstance(paused, Paused)
    assert paused.usage.cost_usd is None
    assert paused.usage.input == 4 * UNPRICED.input


async def test_U47_capped_and_uncapped_runs_report_the_same(tmp_path):
    _, uncapped = await start(tmp_path / "uncapped")
    _, capped = await start(tmp_path / "capped", max_cost_usd=1.0)
    assert isinstance(capped, Paused)
    assert capped.usage == uncapped.usage == calls(4)


async def test_U47_the_paused_figure_is_never_saved(tmp_path):
    _, paused = await start(tmp_path)
    assert paused.usage.cost_usd == Decimal("0.0404")
    # No step saved this sum: it is in none of the files the run wrote, which
    # hold the checkpoints, the state and every store.
    saved = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
    assert b"0.0101" in saved  # each call's own cost is saved with its result
    assert b"0.0404" not in saved
