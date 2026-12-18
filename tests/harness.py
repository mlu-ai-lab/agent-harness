"""Build real public components around deterministic test ports."""

from contract.approvals import ApprovalsExtension
from kernel.agent import Registry, make_agent
from ports.jsonschema import JsonSchemaValidator
from runtimes.langgraph import LangGraphHost
from runtimes.plain import PlainHost
from runtimes.wiring import Backend
from tests.support import AutoHuman, ScriptedModel, Tools, stores


def host(
    root,
    brains,
    *,
    runtime="plain",
    model=None,
    tools=None,
    human=None,
    sink=None,
    observers=(),
    max_steps=50,
    max_cost_usd=None,
    budget=500,
    extensions=(),
    validator=None,
    attempts=None,
    pinner=None,
    database=None,
    spend=None,
):
    """`database`: a SQLite file or a postgresql:// URL; None: `root`'s SQLite file.
    `spend`: a SpendGuard (F8, M3), passed only when given."""
    database = database or stores(root).database
    agents = []
    for brain in brains:
        # A cap only when a test asks: other tests never depend on #49.
        capped = {} if max_cost_usd is None else {"max_cost_usd": max_cost_usd}
        agents.append(
            make_agent(brain, max_steps=max_steps, extensions=extensions, **capped)
        )
    cls = PlainHost if runtime == "plain" else LangGraphHost
    return cls(
        Registry(agents={a.brain.name: a for a in agents}, run_step_budget=budget),
        model=model or ScriptedModel({}),
        tools=tools or Tools(),
        human=human
        if human is not None
        else (AutoHuman() if runtime == "plain" else None),
        sink=sink,
        validator=validator,
        observers=observers,
        database=database,
        pinner=pinner,
        attempts=attempts,
        **({} if spend is None else {"spend": spend}),
    )


def approval_host(root, brains, *, runtime=LangGraphHost, **options):
    """Brains with approvals on one database, a 50-step run budget and JSON
    schema validation. `root`: a postgresql:// URL, or a folder whose SQLite
    file to use. `options` go to the host; `extensions` replaces the approvals."""
    database = root if isinstance(root, str) else stores(root).database
    if "extensions" in options:
        extensions = options.pop("extensions")
    else:
        extensions = [ApprovalsExtension(Backend(database).approvals)]
    agents = [make_agent(b, extensions=extensions) for b in brains]
    options.setdefault("model", ScriptedModel({}))
    options.setdefault("tools", Tools())
    return runtime(
        Registry(agents={a.brain.name: a for a in agents}, run_step_budget=50),
        validator=JsonSchemaValidator(),
        database=database,
        **options,
    )
