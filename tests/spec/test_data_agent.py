"""A3 (M3, #228): the data agent end to end on the plain runtime (B4, ADR 0111).

The agent is `examples/data_agent/` (agent files, metric YAML and data only:
G6), copied to a temp folder. Its default planted case is in its `data/` folder
with `truth.json` (a marketing source switched off). The model is a Pydantic AI
`FunctionModel` behind `PydanticAIModel`, so the test sees each request's
settings (the `cache` setting, P8). It plays the agent generically (ADR 0117):
the lead (the agent with `ask_*` tools) searches the metrics, runs the case's
reference query, delegates to every sub-agent, then answers naming the planted
slice and copying the reference query's numbers with `[q:<id>]` markers; each
sub-agent queries by source, reads the user-level file, and answers with one
cited number. The data agent answers in text (`final_answer {answer}`).
A personal-data sentinel is appended to the data's user-level file.
"""

import csv
import json
import shutil

from pydantic_ai.messages import (
    ModelResponse,
    RequestUsage,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import FunctionModel

from agents.harness import Harness
from kernel.ports import Finished
from ports.model import PydanticAIModel
from tests.blocks import reference_agent
from tests.support import stub_xfail

pytestmark = stub_xfail("#228")


def copy_of(tmp_path):
    source = reference_agent("data_agent")  # NotImplementedError until #228 lands
    target = tmp_path / "data_agent"
    shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__"))
    return target


def add_sentinel(data, personal):
    """Append a fake person carrying `personal` to the user-level file."""
    for path in sorted(data.glob("*.csv")):
        with path.open(newline="") as stream:
            reader = csv.DictReader(stream)
            columns = reader.fieldnames or []
        email = next((c for c in columns if "email" in c.lower()), None)
        if email is None:
            continue
        row = {c: "1" for c in columns} | {email: personal}
        with path.open("a", newline="") as stream:
            csv.DictWriter(stream, columns).writerow(row)
        return path.stem
    raise AssertionError("the data has no user-level file with an email column")


class Investigator:
    """The FunctionModel's function: plays the lead and each sub-agent."""

    def __init__(self, truth, people):
        self.truth, self.people = truth, people
        self.settings: list[dict] = []
        self.answers: list[str] = []

    def __call__(self, messages, info):
        self.settings.append(dict(info.model_settings or {}))
        tools = {t.name for t in info.function_tools}
        turn = sum(isinstance(m, ModelResponse) for m in messages)
        sql = [
            json.loads(p.content) if isinstance(p.content, str) else p.content
            for m in messages
            for p in getattr(m, "parts", [])
            if isinstance(p, ToolReturnPart) and p.tool_name == "sql"
        ]
        delegates = sorted(t for t in tools if t.startswith("ask_"))
        calls = self.lead(turn, delegates, sql) if delegates else self.child(turn, sql)
        return ModelResponse(
            parts=[
                ToolCallPart(name, args, tool_call_id=f"call_{turn}_{i}")
                for i, (name, args) in enumerate(calls)
            ],
            usage=RequestUsage(input_tokens=1000, output_tokens=50),
            model_name="claude-sonnet-4-5",
        )

    def lead(self, turn, delegates, sql):
        if turn == 0:
            return [("search_metrics", {"text": "sessions"})]
        if turn == 1:
            return [("sql", {"query": self.truth["sql"]})]
        if turn == 2:
            return [(d, {"task": "Break the drop down."}) for d in delegates]
        measured = next(r for r in sql if "before" in r["columns"])
        row = dict(zip(measured["columns"], measured["rows"][0], strict=True))
        before, after = row["before"], row["after"]
        q = measured["query_id"]
        where = self.truth["slice"]
        answer = (
            f"The likely cause: {where['dimension']} {where['value']} ({self.truth['cause']})."
            f" Its daily {self.truth['metric']} fell from {before} [q:{q}] to {after}"
            f" [q:{q}], from {self.truth['start']}. Ruled out: the other slices."
        )
        self.answers.append(answer)
        return [("final_answer", {"answer": answer})]

    def child(self, turn, sql):
        if turn == 0:
            by_source = (
                "SELECT source, sum(sessions) AS sessions FROM traffic"
                " GROUP BY source ORDER BY source"
            )
            return [("sql", {"query": by_source})]
        if turn == 1:
            return [("sql", {"query": f"SELECT * FROM {self.people} LIMIT 1000"})]
        first = sql[0]
        value = first["rows"][0][1]
        name, q = first["rows"][0][0], first["query_id"]
        return [("final_answer", {"answer": f"{name} had {value} [q:{q}] sessions."})]


async def test_A3_the_data_agent_finds_the_planted_cause_with_every_number_cited(
    tmp_path, secret_sentinels
):
    folder = copy_of(tmp_path)
    truth = json.loads((folder / "data" / "truth.json").read_text())
    assert truth["slice"]["dimension"] == "source"  # a marketing source switched off
    people = add_sentinel(folder / "data", secret_sentinels.personal)
    script = Investigator(truth, people)
    harness = Harness.from_dir(
        folder / "agents",
        model=PydanticAIModel(FunctionModel(script, model_name="claude-sonnet-4-5")),
        home=tmp_path / "home",
    )
    done = await harness.run("data_agent", "Why did sessions drop?", thread="a3")
    assert isinstance(done, Finished), done
    assert done.result.status == "done", done.result.error
    answer = json.dumps(done.result.answer)
    assert truth["slice"]["value"] in answer and str(truth["start"]) in answer
    assert (
        done.result.answer == script.answers[-1]
    )  # accepted by the checker as written
    # The lead's four turns, and three for each of at least four sub-agents.
    assert len(script.answers) == 1 and len(script.settings) >= 4 + 4 * 3
    assert all(s.get("cache") not in (None, False) for s in script.settings)  # P8
    leaks = secret_sentinels.leaks(answer=answer, home=tmp_path / "home")
    assert leaks == {}, leaks  # not in the answer, the events or the recordings
    record = harness.record(done.run_id)
    assert {c.ref.split(":")[0] for c in record.citations} == {"q"}
    agents = {e.kind for e in record.effects if e.kind.startswith("agent:")}
    assert len(agents) >= 4  # devices, regions, sections, sources (and data quality)
