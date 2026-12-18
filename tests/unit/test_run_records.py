"""E1 regression coverage through the Harness entry point."""

from agents.harness import Harness
from tests.blocks import agent_files
from tests.m3 import RECORD_FILES, record_tools
from tests.support import ScriptedModel, final


async def test_plain_records_survive_a_new_harness_and_later_run(tmp_path):
    folder = agent_files(tmp_path, RECORD_FILES)

    def build():
        return Harness.from_dir(
            folder,
            model=ScriptedModel({("llm:0",): final("answer")}),
            tools=record_tools(),
            home=tmp_path / "home",
            runtime="plain",
        )

    first = await build().run("lead", "first", thread="thread")
    second = await build().run("lead", "second", thread="thread")
    reader = build()
    record = reader.record(first.run_id)
    assert record.input == "first"
    assert record.answer == "answer"
    assert record.trace_id != reader.record(second.run_id).trace_id
    assert [stamp.agent for stamp in record.stamps] == ["lead"]


async def test_record_includes_the_agents_own_ledger(tmp_path):
    from contract.ledger import LedgerExtension
    from contract.sqlite import SQLiteLedgerStore
    from tests.m3 import RECORD_TASK, record_script
    from tests.support import AutoHuman

    folder = agent_files(tmp_path, RECORD_FILES)
    harness = Harness.from_dir(
        folder,
        model=ScriptedModel(record_script()),
        human=AutoHuman(),
        tools=record_tools(),
        home=tmp_path / "home",
        runtime="plain",
        extensions={
            "lead": [LedgerExtension(SQLiteLedgerStore(tmp_path / "separate.sqlite"))]
        },
    )

    finished = await harness.run("lead", RECORD_TASK)
    [side] = harness.record(finished.run_id).outcome
    assert (side.path, side.tool, side.status) == ("tool:1.0", "publish", "done")
