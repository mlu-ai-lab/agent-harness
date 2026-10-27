import pytest

from kernel.pipeline import Allow, Block, CheckContext, Stage, compose
from kernel.ports import ModelRequest
from ports.jsonschema import JsonSchemaValidator
from tests.harness import host
from tests.support import (
    AutoHuman,
    ScriptBrain,
    ScriptedModel,
    Tools,
    call,
    response,
    spec,
)


class ExtensionProbe:
    provides = frozenset()

    def __init__(self, stage, log, answer=None):
        self.stage, self.log, self.answer = stage, log, answer or Allow()

    def check(self, call, ctx):
        assert not hasattr(ctx, "state")
        self.log.append(("check", self.stage))
        return self.answer

    def model_view(self, messages):
        self.log.append(("view", self.stage))
        return messages

    def wrap_tools(self, tools):
        probe = self

        class WrappedTools:
            async def run(self, call, ctx):
                probe.log.append(("tools", probe.stage))
                return await tools.run(call, ctx)

        return WrappedTools()

    def wrap_model(self, model):
        probe = self

        class WrappedModel:
            async def complete(self, request):
                probe.log.append(("model", probe.stage))
                return await model.complete(request)

        return WrappedModel()


@pytest.mark.xfail(strict=True, reason="#3", raises=NotImplementedError)
async def test_U17_fixed_stage_order_for_checks_wrappers_and_views():
    log = []
    probes = [ExtensionProbe(stage, log) for stage in Stage]
    for registered in (probes, list(reversed(probes)), probes[3:] + probes[:3]):
        pipeline = compose(registered)
        log.clear()
        pipeline.check(
            call(),
            CheckContext(spec=spec(), agent="test", path=("tool:0.0",), call_counts={}),
        )
        pipeline.model_view([])
        await pipeline.wrap_tools(Tools()).run(call().call, object())
        model = ScriptedModel({("llm:0",): response("ok")})
        await pipeline.wrap_model(model).complete(
            ModelRequest(path=("llm:0",), messages=[])
        )
        for action in ("check", "view", "tools", "model"):
            assert [stage for kind, stage in log if kind == action] == list(Stage)


@pytest.mark.xfail(strict=True, reason="#3", raises=NotImplementedError)
@pytest.mark.parametrize("reverse", [False, True])
def test_U17_block_beats_allow_in_either_registration_order(reverse):
    extensions = [
        ExtensionProbe(Stage.GUARDRAILS, [], Allow()),
        ExtensionProbe(Stage.GUARDRAILS, [], Block(reason="blocked")),
    ]
    pipeline = compose(list(reversed(extensions)) if reverse else extensions)
    result = pipeline.check(
        call(), CheckContext(spec=spec(), agent="test", path=(), call_counts={})
    )
    assert isinstance(result, Block) and result.reason == "blocked"


@pytest.mark.xfail(strict=True, reason="#3", raises=NotImplementedError)
async def test_U17_invalid_args_precede_approval(tmp_path):
    tools, human = Tools(), AutoHuman()
    brain = ScriptBrain(
        [[call(args={"value": 42})]], tools=[spec(requires_approval=True)]
    )
    approval = ExtensionProbe(Stage.APPROVAL, [])
    approval.provides = frozenset({"approvals"})
    await host(
        tmp_path,
        [brain],
        tools=tools,
        human=human,
        extensions=[approval],
        validator=JsonSchemaValidator(),
    ).start("t", "test", "task")
    assert human.requests == tools.calls == []
    assert brain.folded[0][0].error_kind == "invalid_args"


@pytest.mark.xfail(strict=True, reason="#3", raises=NotImplementedError)
@pytest.mark.parametrize(
    "schema",
    [
        {
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": ["value"],
        },
        {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["value"],
        },
    ],
)
def test_U17_argument_validator_honours_schema(schema):
    validator = JsonSchemaValidator()
    assert validator.validate(schema, {"value": "yes"}) == []
    assert validator.validate(schema, {})


@pytest.mark.xfail(strict=True, reason="#3", raises=NotImplementedError)
@pytest.mark.parametrize("reverse", [False, True])
async def test_U17_full_tool_execution_order(tmp_path, reverse):
    from contract.approvals import ApprovalsExtension
    from contract.ledger import LedgerExtension
    from contract.permissions import PermissionsExtension
    from contract.sqlite import SQLiteApprovalStore, SQLiteLedgerStore
    from tests.support import MemorySink

    trace = []
    database = tmp_path / "harness.sqlite"

    class Validator:
        def validate(self, schema, args):
            trace.append("validate")
            return []

    class Human(AutoHuman):
        async def ask(self, requests):
            trace.append("approval")
            return await super().ask(requests)

    class Ledger:
        def __init__(self):
            self.inner = SQLiteLedgerStore(database)

        def get(self, key):
            trace.append("ledger")
            return self.inner.get(key)

        def start(self, key):
            return self.inner.start(key)

        def finish(self, key, result):
            return self.inner.finish(key, result)

        def clear(self, key):
            return self.inner.clear(key)

    class Tool(Tools):
        async def run(self, call, ctx):
            trace.append("tool")
            return await super().run(call, ctx)

    class Sink(MemorySink):
        def emit(self, scope, key, event):
            if event["type"] == "TOOL_CALL_RESULT":
                trace.append("events")
            super().emit(scope, key, event)

    class Redact:
        stage = Stage.REDACT
        provides = frozenset()

        def wrap_tools(self, tools):
            class Wrapped:
                async def run(self, call, ctx):
                    result = await tools.run(call, ctx)
                    trace.append("redact")
                    return result

            return Wrapped()

    class Guard:
        stage = Stage.GUARDRAILS
        provides = frozenset()

        def check(self, call, ctx):
            trace.append("guardrails")
            return Allow()

    gated = spec(requires_approval=True, risk="write")
    extensions = [
        PermissionsExtension([gated]),
        Guard(),
        ApprovalsExtension(SQLiteApprovalStore(database)),
        LedgerExtension(Ledger()),
        Redact(),
    ]
    brain = ScriptBrain([[call()]], tools=[gated])
    from kernel.agent import build_registry, make_agent
    from runtimes.plain import PlainHost

    h = PlainHost(
        build_registry(
            [
                make_agent(
                    brain,
                    extensions=list(reversed(extensions)) if reverse else extensions,
                )
            ]
        ),
        model=ScriptedModel({}),
        tools=Tool(),
        human=Human(),
        sink=Sink(),
        validator=Validator(),
    )
    await h.start("t", "test", "task")
    assert trace == [
        "validate",
        "guardrails",
        "approval",
        "ledger",
        "tool",
        "redact",
        "events",
    ]
