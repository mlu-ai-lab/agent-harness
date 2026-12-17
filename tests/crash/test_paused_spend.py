"""X11 (#146, ADR 0065): a kill during a paused child's model call (K11, D2).

U47's run that pauses twice (tests/spend_scenario.py, `asks=2`), with a cost
cap, so the host marks each model call before it starts. After the first
approval the process is killed right after the model served `gated`'s second
call, whose result is lost. `fast` finished before the first pause, so no other
call is in flight. Resumed, the run pauses again: its spend includes the lost
call's charge (ADR 0062), one call at `gated`'s basis, its largest saved call.
"""

import pytest

from kernel.ports import Finished, Paused, Usage
from tests.spend_scenario import CALL, calls
from tests.support import backends, run_module

DRIVER = "tests.spend_scenario"
CAP = "1.0"
KILLED = "after_llm:/agent:0.1/llm:1"


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_X11_a_lost_call_is_in_the_paused_spend_once(tmp_path, tmp_stores):
    database = [tmp_stores.database] if tmp_stores.backend == "postgres" else []

    def step(folder, mode, *, crash=None):
        status = run_module(DRIVER, folder, mode, 2, CAP, *database, crash=crash)
        if status is None:  # killed
            return None
        return Paused.model_validate(status) if "requests" in status else status

    clean, killed = tmp_path / "clean", tmp_path / "killed"
    step(clean, "start")
    uninterrupted = step(clean, "approve")
    assert isinstance(uninterrupted, Paused)
    assert uninterrupted.usage == calls(5)

    first = step(killed, "start")
    assert isinstance(first, Paused) and first.usage == calls(4)
    assert step(killed, "approve", crash=KILLED) is None
    paused = step(killed, "resume")
    assert isinstance(paused, Paused)
    charge = Usage(cost_usd=CALL.cost_usd)  # one lost call at the basis
    assert paused.usage == uninterrupted.usage + charge

    finished = Finished.model_validate(step(killed, "approve"))
    # The calls after the pause: `gated`'s answer, then the lead's.
    assert finished.result.usage == paused.usage + calls(2)
