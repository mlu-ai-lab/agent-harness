"""Results the tool-stage blocks answer themselves (#205, ADR 0124): run_command and
the workspace's file tools go through the redact stage like every other tool
result, so a long command log is saved as a run file and a secret is redacted."""

import json
import re
import sqlite3

from contract.sqlite import SQLiteRunFiles
from kernel.pipeline import Stage
from kernel.ports import Finished
from tests.blocks import blocks_harness, requests_at, seen
from tests.support import ScriptedModel, final, response, text

SECRET = "sk-live-4f9a2c71"
LOG = " ".join(f"step {i:03d} ok" for i in range(60))  # 659 characters

AGENT = """---
description: Runs commands
sandbox: {{}}
{extra}
---
You run commands.
"""


class Redacts:
    """A redact-stage block that hides SECRET in every result and failure."""

    stage, provides = Stage.REDACT, frozenset({"redaction"})

    def wrap_tools(self, tools):
        class Redacted:
            async def run(self, call, ctx):
                value = await tools.run(call, ctx)
                text = json.dumps(value) if not isinstance(value, str) else value
                if SECRET not in text:
                    return value
                return text.replace(SECRET, "[redacted]")

        return Redacted()


def command(call_id, text):
    return response(calls=[(call_id, "run_command", {"command": text})])


async def test_a_long_command_log_is_saved_as_a_run_file(tmp_path, fake_sandbox):
    files = {
        "runner": AGENT.format(
            extra="outputs: {limit_chars: 200, head_chars: 40, tail_chars: 20}"
        )
    }
    model = ScriptedModel(
        {("llm:0",): command("c0", f"echo {LOG}"), ("llm:1",): final("built")}
    )
    h = blocks_harness(tmp_path, files, model, sandbox=fake_sandbox)
    done = await h.run("runner", "Build it.", thread="t1")
    assert isinstance(done, Finished) and done.result.answer == "built"
    shown = text(requests_at(model, ("llm:1",))[0].messages[-1])  # the result
    assert shown.startswith('{"exit_code": 0, "stdout": "step 000')  # the head
    assert shown.endswith('"stderr": ""}') and "step 030" not in shown  # the tail
    [path] = re.findall(r"`(outputs/[^`]+)`", shown)
    saved = json.loads(SQLiteRunFiles(h.database).read("t1", done.run_id, path))
    assert saved == {"exit_code": 0, "stdout": LOG + "\n", "stderr": ""}


async def test_a_secret_in_a_command_output_is_redacted(tmp_path, fake_sandbox):
    model = ScriptedModel(
        {("llm:0",): command("c0", f"echo token {SECRET}"), ("llm:1",): final("ok")}
    )
    h = blocks_harness(
        tmp_path,
        {"runner": AGENT.format(extra="")},
        model,
        sandbox=fake_sandbox,
        extensions={"runner": [Redacts()]},
    )
    done = await h.run("runner", "Show the token.", thread="t1")
    assert isinstance(done, Finished) and done.result.answer == "ok"
    shown = seen(requests_at(model, ("llm:1",))[0])
    assert "token [redacted]" in shown
    with sqlite3.connect(h.database) as db:  # nor the ledger, events, recordings
        listed = db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        tables = [row[0] for row in listed]
        rows = [db.execute(f'SELECT * FROM "{t}"').fetchall() for t in tables]
    assert SECRET not in repr(rows).replace("echo token " + SECRET, "")


async def test_a_secret_in_a_workspace_file_is_redacted(tmp_path, fake_sandbox):
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "config.env").write_text(f"API_KEY={SECRET}\n")
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("c0", "read_file", {"path": "config.env"})]),
            ("llm:1",): final("read"),
        }
    )
    h = blocks_harness(
        tmp_path,
        {"coder": AGENT.format(extra=f"workspace: {folder}")},
        model,
        sandbox=fake_sandbox,
        extensions={"coder": [Redacts()]},
    )
    done = await h.run("coder", "Read the config.", thread="t1")
    assert isinstance(done, Finished) and done.result.answer == "read"
    shown = seen(requests_at(model, ("llm:1",))[0])
    assert "API_KEY=[redacted]" in shown and SECRET not in shown


async def test_the_guardrails_block_redacts_a_command_before_it_is_cut(
    tmp_path, fake_sandbox
):
    key = "AKIAIOSFODNN7EXAMPLE"  # AWS's documented example access key
    files = {
        "runner": AGENT.format(
            extra="guardrails: {redact: true, injection: off}\n"
            "outputs: {limit_chars: 200, head_chars: 40, tail_chars: 20}"
        )
    }
    model = ScriptedModel(
        {
            ("llm:0",): command("c0", f"echo key {key}"),
            ("llm:1",): command("c1", f"echo {LOG} {key}"),
            ("llm:2",): final("ok"),
        }
    )
    h = blocks_harness(tmp_path, files, model, sandbox=fake_sandbox)
    done = await h.run("runner", "Go.", thread="t1")
    assert isinstance(done, Finished) and done.result.answer == "ok"
    short = text(requests_at(model, ("llm:1",))[0].messages[-1])
    assert "key [redacted:aws_access_key]" in short and key not in short
    long = text(requests_at(model, ("llm:2",))[0].messages[-1])
    [path] = re.findall(r"`(outputs/[^`]+)`", long)
    saved = SQLiteRunFiles(h.database).read("t1", done.run_id, path).decode()
    assert key not in saved and "[redacted:aws_access_key]" in saved
