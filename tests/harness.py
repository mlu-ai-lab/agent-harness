"""Build real public components around deterministic test ports."""

from contract.approvals import ApprovalsExtension
from contract.ledger import LedgerExtension
from contract.permissions import PermissionsExtension
from contract.sqlite import SQLiteApprovalStore, SQLiteAttemptStore, SQLiteLedgerStore
from kernel.agent import build_registry, make_agent
from ports.jsonschema import JsonSchemaValidator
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
    budget=500,
    extensions=None,
    pinner=None,
):
    database = stores(root).database
    agents = []
    for brain in brains:
        installed = (
            extensions
            if extensions is not None
            else [
                PermissionsExtension(brain.tools),
                LedgerExtension(SQLiteLedgerStore(database)),
                ApprovalsExtension(SQLiteApprovalStore(database)),
            ]
        )
        agents.append(make_agent(brain, max_steps=max_steps, extensions=installed))
    cls = PlainHost if runtime == "plain" else LangGraphHost
    return cls(
        build_registry(agents, run_step_budget=budget),
        model=model or ScriptedModel({}),
        tools=tools or Tools(),
        human=human
        if human is not None
        else (AutoHuman() if runtime == "plain" else None),
        sink=sink,
        validator=JsonSchemaValidator(),
        observers=observers,
        database=database,
        pinner=pinner,
        attempts=SQLiteAttemptStore(database),
    )
