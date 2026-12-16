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
