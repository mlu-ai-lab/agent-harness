"""Build real public components around deterministic test ports."""

from kernel.agent import Registry, make_agent
from runtimes.langgraph import LangGraphHost
from runtimes.plain import PlainHost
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
):
    """`database`: a SQLite file or a postgresql:// URL; None: `root`'s SQLite file."""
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
    )
