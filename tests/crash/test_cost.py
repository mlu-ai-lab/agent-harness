"""X10 (M1b, #83): kills during model calls never re-bill past the cost cap (K11).

A lead with two parallel counters shares one cap (scenario `capped`); every
model call costs PRICE. Each killed process lost the result of the model call
it had just been served, which the provider still bills.
"""

import tomllib
from decimal import Decimal

import pytest

from tests.scenario import CAP
from tests.support import PRICE, ROOT, ExecutionLog, backends

# The bug is live today, so the SQLite leg fails on its assertion, not a stub.
KNOWN = pytest.mark.xfail(
    strict=True, raises=(AssertionError, NotImplementedError), reason="#83"
)
RUNNING_AGENTS = 3  # the lead and its two counters
CHECKS = ROOT / ".claude" / "skills" / "formal-verify" / "models" / "checks.toml"


@pytest.mark.parametrize(
    "tmp_stores",
    [pytest.param(p.values[0], marks=[KNOWN], id=p.id) for p in backends("#83")],
    indirect=True,
)
def test_X10_kills_never_rebill_past_the_cap(tmp_path, crash_runner):
    kills = 0
    code, done = crash_runner("start", scenario="capped", crash="llm_call:2")
    while code == 9 and kills < 2:
        kills += 1
        code, done = crash_runner("resume", scenario="capped", crash="llm_call:2")
    kills += code == 9
    assert kills == 3
    while done is None:
        code, done = crash_runner("resume", scenario="capped")
    served = sum(ExecutionLog(tmp_path / "executions.log").counts().values())
    assert served * PRICE <= Decimal(str(CAP)) + RUNNING_AGENTS * PRICE
    result = done["status"]["result"]
    if result["status"] == "stopped":
        assert result["error"] == "cost budget spent"
    else:
        assert result["status"] == "done"
        assert Decimal(result["usage"]["cost_usd"]) <= Decimal(str(CAP))
    [cost_cap] = [
        c for c in tomllib.loads(CHECKS.read_text())["check"] if c["name"] == "cost-cap"
    ]
    assert not cost_cap.get("breaks"), (
        "just formal still expects BilledWithinBound to break"
    )
