"""Ticket #3: tool pipeline and permissions through their public seams."""

import pytest

from contract.permissions import PermissionsExtension
from kernel.agent import Registry, make_agent
from kernel.effects import CallLLM, ToolFailure
from kernel.pipeline import Allow, Block, CheckContext, NeedsApproval, Stage, compose
from ports.jsonschema import JsonSchemaValidator
from runtimes.plain import PlainHost
from tests.support import ScriptBrain, ScriptedModel, Tools, call, response, spec


def plain(brain, *, extensions=(), tools=None, model=None):
    agent = make_agent(brain, extensions=extensions)
    return PlainHost(
        Registry({brain.name: agent}, 500),
        model=model or ScriptedModel({}),
        tools=tools or Tools(),
        validator=JsonSchemaValidator(),
    )


class Policy:
    provides = frozenset()

    def __init__(self, stage, answer, seen=None):
        self.stage, self.answer, self.seen = stage, answer, seen

    def check(self, call, ctx):
        if self.seen is not None:
            self.seen.append(ctx)
        return self.answer


def ctx():
    return CheckContext(spec=spec(), agent="test", path=("tool:0.0",), call_counts={})


@pytest.mark.parametrize(
    "answers,expected",
    [
        ([], Allow),
        ([Allow(), NeedsApproval(reason="ask")], NeedsApproval),
        ([NeedsApproval(reason="ask"), Block(reason="no")], Block),
        ([Block(reason="no"), NeedsApproval(reason="ask"), Allow()], Block),
    ],
)
def test_most_restrictive_check_wins(answers, expected):
    for ordered in (answers, list(reversed(answers))):
        pipeline = compose([Policy(Stage.GUARDRAILS, a) for a in ordered])
        assert isinstance(pipeline.check(call(), ctx()), expected)


def test_compose_skips_members_an_extension_does_not_define():
    class ViewOnly:
        stage, provides = Stage.REDACT, frozenset({"redaction"})

        def model_view(self, messages):
            return [*messages, "seen"]

    tools = Tools()
    pipeline = compose([ViewOnly(), Policy(Stage.ALLOWLIST, Allow())])
    assert pipeline.provides == frozenset({"redaction"})
    assert pipeline.model_view(["m"]) == ["m", "seen"]
    assert pipeline.wrap_tools(tools) is tools
    assert isinstance(pipeline.check(call(), ctx()), Allow)


def test_validator_defaults_to_draft_2020_12_and_honours_dollar_schema():
    tuple_schema = {
        "type": "object",
        "properties": {"pair": {"type": "array", "prefixItems": [{"type": "string"}]}},
    }
    validator = JsonSchemaValidator()
    errors = validator.validate(tuple_schema, {"pair": [1]})
    assert len(errors) == 1 and "pair" in errors[0]
    # Draft 7 has no prefixItems keyword, so the same arguments pass.
    draft7 = {**tuple_schema, "$schema": "http://json-schema.org/draft-07/schema#"}
    assert validator.validate(draft7, {"pair": [1]}) == []


async def test_unknown_tool_is_invalid_args_and_never_reaches_tools():
    brain = ScriptBrain([[call("not_given")]], tools=[spec()])
    tools = Tools()
    await plain(brain, tools=tools).start("t", "test", "task")
    assert tools.calls == []
    assert brain.folded[0][0].error_kind == "invalid_args"


async def test_tool_outside_permissions_allowlist_is_invalid_args():
    given, narrowed = spec("echo"), spec("other")
    brain = ScriptBrain([[call("echo")]], tools=[given, narrowed])
    tools = Tools()
    await plain(
        brain, tools=tools, extensions=[PermissionsExtension([narrowed])]
    ).start("t", "test", "task")
    assert tools.calls == []
    assert brain.folded[0][0].error_kind == "invalid_args"


async def test_call_limit_applies_per_run_in_listed_order():
    batch = [call(effect_id=f"tool:0.{i}") for i in range(3)]
    later = [[call(effect_id=f"tool:{turn}.0")] for turn in (1, 2)]
    brain = ScriptBrain([batch, *later], tools=[spec()])
    tools = Tools()
    await plain(
        brain,
        tools=tools,
        extensions=[PermissionsExtension([spec()], limits={"echo": 2})],
    ).start("t", "test", "task")
    assert [ctx.scope.path for _, ctx in tools.calls] == [("tool:0.0",), ("tool:0.1",)]
    # An allowlist-stage rejection is invalid_args, so the third one is permanent.
    kinds = [[r.error_kind for r in batch] for batch in brain.folded]
    assert kinds == [[None, None, "invalid_args"], ["invalid_args"], ["permanent"]]


async def test_guardrail_block_is_permanent_and_check_sees_no_brain_state():
    seen = []
    brain = ScriptBrain(
        [
            [call(args={"value": "a"})],
            [call(effect_id="tool:1.0", args={"value": "b"})],
        ],
        tools=[spec()],
    )
    tools = Tools()
    guard = Policy(Stage.GUARDRAILS, Allow(), seen)
    host = plain(brain, tools=tools, extensions=[guard])
    await host.start("t", "test", "task")
    assert [(c.agent, c.path, c.call_counts) for c in seen] == [
        ("test", ("tool:0.0",), {}),
        ("test", ("tool:1.0",), {"echo": 1}),
    ]
    # mcp_server comes from the run's pin (P3), never from brain state.
    assert set(CheckContext.model_fields) == {
        "spec",
        "agent",
        "path",
        "call_counts",
        "mcp_server",
    }

    guard.answer = Block(reason="pii in args")
    blocked = ScriptBrain([[call(args={"value": "a"})]], tools=[spec()])
    await plain(blocked, tools=tools, extensions=[guard]).start("t", "test", "task")
    assert len(tools.calls) == 2
    assert blocked.folded[0][0].error_kind == "permanent"
    assert blocked.folded[0][0].error == "pii in args"


async def test_third_invalid_args_strike_per_tool_is_permanent():
    bad = {"value": 1}
    brain = ScriptBrain(
        [
            [call(args=bad), call("other", effect_id="tool:0.1", args=bad)],
            [call(effect_id="tool:1.0", args=bad)],
            [call(effect_id="tool:2.0")],
            [call(effect_id="tool:3.0", args=bad)],
        ],
        tools=[spec(), spec("other")],
    )
    tools = Tools(ToolFailure("invalid_args", "rejected by the service"))
    await plain(brain, tools=tools).start("t", "test", "task")
    kinds = [[r.error_kind for r in batch] for batch in brain.folded]
    # Schema failures and tool-raised invalid_args both count; "other" has its own count.
    assert kinds == [
        ["invalid_args", "invalid_args"],
        ["invalid_args"],
        ["permanent"],
        ["permanent"],
    ]


async def test_model_view_and_model_wrappers_apply_to_model_calls():
    class View:
        stage, provides = Stage.GUARDRAILS, frozenset()

        def model_view(self, messages):
            return [m for m in messages if m != "secret"]

        def wrap_model(self, model):
            class Wrapped:
                async def complete(self, request):
                    result = await model.complete(request)
                    return result.model_copy(update={"finish_reason": "wrapped"})

            return Wrapped()

    brain = ScriptBrain([[CallLLM(effect_id="llm:0", messages=["hi", "secret"])]])
    model = ScriptedModel({("llm:0",): response("ok")})
    await plain(brain, model=model, extensions=[View()]).start("t", "test", "task")
    assert model.requests[0].messages == ["hi"]
    assert brain.folded[0][0].value["finish_reason"] == "wrapped"


# ---- #205: a result a tool-stage extension answers itself still passes through
# the stages after it (REDACT, EVENTS), as every other tool result does.


class Answers:
    """A tool-stage extension that answers `name` itself, as the sandbox,
    workspace and skills blocks do; it passes every other call on."""

    stage, provides = Stage.TOOL, frozenset()

    def __init__(self, name, result=None, failure=None, log=None):
        self.name, self.result, self.failure = name, result, failure
        self.log = log if log is not None else []

    def wrap_tools(self, tools):
        extension = self

        class Answering:
            async def run(self, call, ctx):
                extension.log.append(("tool-stage", call.name))
                if call.name != extension.name:
                    return await tools.run(call, ctx)
                if extension.failure is not None:
                    raise extension.failure
                return extension.result

        return Answering()


class Marks:
    """A later-stage wrapper that tags each result (and failure message) it sees."""

    provides = frozenset()

    def __init__(self, stage, log):
        self.stage, self.log = stage, log

    def wrap_tools(self, tools):
        extension = self

        class Marked:
            async def run(self, call, ctx):
                extension.log.append((extension.stage.name, call.name))
                try:
                    value = await tools.run(call, ctx)
                except ToolFailure as failure:
                    raise ToolFailure(
                        failure.kind,
                        f"{failure} [{extension.stage.name}]",
                        nothing_sent=failure.nothing_sent,
                    ) from None
                return f"{value} [{extension.stage.name}]"

        return Marked()


async def test_a_result_answered_at_the_tool_stage_passes_the_later_stages():
    log = []
    extensions = [Marks(Stage.EVENTS, log), Marks(Stage.REDACT, log)]
    extensions.append(Answers("run_command", "secret output", log=log))
    for registered in (extensions, list(reversed(extensions))):
        log.clear()
        port = compose(registered).wrap_tools(Tools())
        value = await port.run(call("run_command").call, object())
        # Wrapped as if the extension were the tool: EVENTS inside REDACT.
        assert value == "secret output [EVENTS] [REDACT]"
        assert log == [
            ("tool-stage", "run_command"),
            ("REDACT", "run_command"),
            ("EVENTS", "run_command"),
        ]


async def test_a_call_passed_on_is_marked_once_in_stage_order():
    log = []
    tools = Tools(result="plain")
    port = compose(
        [Answers("run_command", "x", log=log), Marks(Stage.REDACT, log)]
    ).wrap_tools(tools)
    assert await port.run(call("lookup").call, object()) == "plain [REDACT]"
    assert log == [("tool-stage", "lookup"), ("REDACT", "lookup")]
    assert len(tools.calls) == 1


async def test_a_failure_answered_at_the_tool_stage_passes_the_later_stages():
    failure = ToolFailure("permanent", "token sk-1 refused", nothing_sent=True)
    port = compose(
        [Answers("read_skill", failure=failure), Marks(Stage.REDACT, [])]
    ).wrap_tools(Tools())
    with pytest.raises(ToolFailure) as raised:
        await port.run(call("read_skill").call, object())
    assert str(raised.value) == "token sk-1 refused [REDACT]"
    assert raised.value.kind == "permanent" and raised.value.nothing_sent


async def test_other_errors_from_the_tool_stage_are_raised_as_they_are():
    class Crash(Exception):
        pass

    log = []
    port = compose(
        [Answers("run_command", failure=Crash("killed")), Marks(Stage.REDACT, log)]
    ).wrap_tools(Tools())
    with pytest.raises(Crash):
        await port.run(call("run_command").call, object())
    assert log == []


async def test_nested_tool_stage_extensions_pass_the_later_stages_once():
    log = []
    outer, inner = Answers("a", "A", log=log), Answers("b", "B", log=log)
    port = compose([outer, inner, Marks(Stage.REDACT, log)]).wrap_tools(Tools())
    assert await port.run(call("b").call, object()) == "B [REDACT]"
    assert await port.run(call("a").call, object()) == "A [REDACT]"


async def test_concurrent_calls_keep_their_own_answers():
    import asyncio

    class Slow:
        stage, provides = Stage.TOOL, frozenset()

        def wrap_tools(self, tools):
            class Answering:
                async def run(self, call, ctx):
                    if call.name == "slow":
                        await asyncio.sleep(0.01)
                        return "slow"
                    return await tools.run(call, ctx)

            return Answering()

    port = compose([Slow(), Marks(Stage.REDACT, [])]).wrap_tools(Tools(result="fast"))
    slow, fast = await asyncio.gather(
        port.run(call("slow").call, object()), port.run(call("fast").call, object())
    )
    assert (slow, fast) == ("slow [REDACT]", "fast [REDACT]")
