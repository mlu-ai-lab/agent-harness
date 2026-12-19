"""U22's migration rule on the real investigation brain (K1, K9, ADR 0025, #78).

The golden is stored at the brain's current state version, so an effect-path
change that ships without its own migration (a higher state version and an
`upgrades` step from the stored one) fails, naming the first changed path.
"""

import json

import pytest

from contract.version import stamp
from kernel.brain import Pins
from tests.scenario import build
from tests.spec.test_toolloop import GOLDEN, check_golden


def investigator(tmp_path, skill_factory):
    skill_factory()
    h, _ = build(tmp_path, "plain")
    return h.registry.agents["investigator"]


def test_the_golden_is_stored_at_the_brains_state_version(tmp_path, skill_factory):
    agent = investigator(tmp_path, skill_factory)
    golden = json.loads(GOLDEN.read_text())
    assert golden["state_version"] == stamp(agent, Pins()).state_version


def test_a_path_change_without_its_own_migration_fails(tmp_path, skill_factory):
    agent = investigator(tmp_path, skill_factory)
    version = stamp(agent, Pins()).state_version
    golden = json.loads(GOLDEN.read_text())
    changed = [*golden["paths"][:2], ["llm:9"], *golden["paths"][3:]]
    # The brain's existing upgrades (P6's v1 -> v2) don't migrate this change.
    with pytest.raises(AssertionError, match=r"first at llm:9 "):
        check_golden(changed, golden, version, agent.brain.upgrades)
    # Its own migration does: a higher version with a step from the stored one.
    upgrades = {**agent.brain.upgrades, version: dict}
    check_golden(changed, golden, version + 1, upgrades)
