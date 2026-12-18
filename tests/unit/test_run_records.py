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
