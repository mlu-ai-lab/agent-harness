"""L6 (M3, #229, nightly): the data agent on a real model (B4, ADR 0111).

On one fixed synthetic case it finds the planted cause, and on the GA4 slice it
answers one fixed question; every number is cited and the checker accepts it
(the run is `done` with `citations: strict`). Skipped while no provider is set,
as L3-L5 are.
"""

import json
import shutil

import pytest

from agents.harness import Harness
from kernel.ports import Finished
from tests.blocks import reference_agent
from tests.live.test_reference_agents import KEYS

pytestmark = pytest.mark.xfail(strict=True, raises=NotImplementedError, reason="#229")

GA4_QUESTION = (
    "In the GA4 slice, which device category had the most page_view events?"
    " Cite every number."
)


@pytest.fixture
def live_model():
    """As L3-L5's: HARNESS_REFERENCE_MODEL, a provider key, or Vertex via `just live`."""
    import os

    from ports.model import PydanticAIModel

    model = os.environ.get("HARNESS_REFERENCE_MODEL")
    model = model or next((m for k, m in KEYS.items() if os.environ.get(k)), None)
    model = model or os.environ.get("HARNESS_LIVE_MODEL")
    if model is None:
        pytest.skip("no provider key is set")
    return PydanticAIModel(model)


def copy_of(tmp_path):
    target = tmp_path / "data_agent"
    shutil.copytree(reference_agent("data_agent"), target)
    return target


async def test_L6_the_data_agent_finds_the_planted_cause(tmp_path, live_model):
    folder = copy_of(tmp_path)
    truth = json.loads((folder / "data" / "truth.json").read_text())
    harness = Harness.from_dir(
        folder / "agents", model=live_model, home=tmp_path / "home"
    )
    done = await harness.run("data_agent", "Why did sessions drop?")
    assert isinstance(done, Finished) and done.result.status == "done", done
    answer = json.dumps(done.result.answer)
    assert truth["slice"]["value"] in answer
    assert "[q:" in answer


async def test_L6_the_data_agent_answers_a_question_on_the_ga4_slice(
    tmp_path, live_model
):
    folder = copy_of(tmp_path)
    harness = Harness.from_dir(
        folder / "agents", model=live_model, home=tmp_path / "home"
    )
    done = await harness.run("data_agent", GA4_QUESTION)
    assert isinstance(done, Finished) and done.result.status == "done", done
    assert "[q:" in json.dumps(done.result.answer)
