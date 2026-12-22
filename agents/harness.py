"""The simple agent API (ADR 0018): sugar over make_agent, build_registry and a host.

    harness = Harness.from_dir("agents", model=model, tools=[count_words])
    status = await harness.run("lead", "How many words in 'the quick brown fox'?")

`Harness` is a composition root. It loads markdown agent files, builds each agent
with `make_agent` and `build_registry`, and builds one host with its stores on one
backend: SQLite under `home`, or the Postgres database `database` names. The
only choices it makes are which extensions each agent gets and which stores and
host to build. On Postgres it opens one shared connection pool for every store,
the thread lock and the checkpointer (#110, ADR 0085); `close()` closes it.
Everything it builds is public (`registry`, `tool_port`, `host`, `outbox`,
`database`, `pool`), and `explain()` prints it.

For an agent it builds (a markdown file or a bare Brain), the layer adds each of
these unless your own extensions for that agent already provide the capability:
- `LedgerExtension` when a tool isn't `read` (invariants 6 and 9). It also lists
  side effects, which a delegate with such tools needs (K4).
- `ApprovalsExtension` when a tool requires approval (invariants 7 and 9), or
  when the agent asks questions (`ask_user`, F9): their answers are saved in
  the same store, so a crashed run never asks again.
- `SkillsExtension` when the agent has skills (C3). The host then gets a Pinner,
  and `skills=` must name the sources: the layer never invents one.
- `PermissionsExtension` with the brain's tools, always (C4).
- `SandboxExtension` and its reattach stage when the agent file says `sandbox:`
  (F7). The run's sandbox is deleted when the run finishes; one older than its
  `ttl_s` is deleted when this Harness starts a run.
- `WorkspaceExtension` and its copy stage when the agent file says `workspace:`
  (F2): the folder is copied into the run's sandbox, the file tools work on the
  copy, and `apply_changes` writes an approved patch to the real files.
- `GuardrailsExtension` when the agent file says `guardrails:` (F6): Harness's
  redactor and injection check on every tool result, inside the tool's step.
- `CompactionExtension` when the agent file says `compaction:` (F4): its trims
  on every model view, through Harness; the brain gets the summary triggers.
- `MemoryExtension` and its tools `remember` and `recall` when the agent file
  says `memory:` (F3), over `Harness(memory=...)` or the built-in provider on
  the Harness's database. A run whose memory scope lacks its ids fails closed
  before anything runs.

An explicit `Agent` from `make_agent` is taken as it is, so every kernel check
(`FailClosed`, `DelegationError`) still fires for it. That, or building a host
from `harness.registry` yourself, is the escape hatch.
"""

import asyncio
import contextlib
import logging
import tempfile
import time
import weakref
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from copy import copy
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from pydantic import JsonValue

from agents.agentfile import (
    AgentFile,
    Compaction,
    apply_defaults,
    load_agent_file,
    resolve,
)
from agents.agentfile import Sandbox as SandboxConfig
from agents.personal_sources import PersonalSource, PersonalSources
from agents.records import build_record
from agents.toolloop import ToolLoopBrain, delegate_spec
from agents.tools import FunctionTool, FunctionTools
from contract.approvals import ASK_USER, ApprovalDesk, ApprovalsExtension
from contract.audit import AuditEvent, AuditSink
from contract.client_tools import client_tool_mutates
from contract.erasure import (
    Eraser,
    EraseStore,
    ErasureJob,
    ErasureReceipt,
    ErasureUnavailable,
    TraceErasureUnwired,
)
from contract.evals import Case, Environment, SavedEvalCase
from contract.extras import MissingExtra
from contract.fence import fenced
from contract.forks import ForkPrincipal
from contract.ledger import (
    LedgerExtension,
    merge,
)
from contract.memory import MemoryProvider
from contract.observer import Observer
from contract.outbox import Outbox
from contract.permissions import PermissionsExtension
from contract.pinning import Pinner
from contract.real_data import DestinationPolicy, DestinationUse
from contract.real_data_audit import AuditObserver
from contract.records import RecordSink, RunRecord
from contract.run_input import RunTask, task_text, user_task
from contract.sandbox import SandboxBackend
from contract.settings import load_settings
from contract.spend import SpendLimit
from contract.timeline import TimelineObserver
from features.compaction import CompactionExtension
from features.data import SEARCH_METRICS, SQL, DataExtension, load_metrics
from features.guardrails import GuardrailsExtension
from features.masking import (
    MaskedHuman,
    MaskedMemory,
    MaskedModel,
    Masking,
    MaskToolResults,
    StandInCodes,
    mask_answers,
)
from features.memory import MEMORY_TOOLS, MemoryExtension
from features.outputs import READ_OUTPUT, LargeOutputsExtension
from features.sandbox import (
    RUN_COMMAND,
    SandboxExtension,
    release,
    run_command_spec,
    sweep,
)
from features.skills import (
    READ_SKILL,
    SkillLibrary,
    SkillsExtension,
    SkillSource,
    yaml_mapping,
)
from features.spend import SpendLimits
from features.workspace import (
    APPLY_CHANGES,
    DEFAULT_SNAPSHOT_MAX_BYTES,
    FILE_TOOLS,
    WorkspaceExtension,
    workspace_specs,
)
from kernel.agent import (
    Agent,
    DelegationError,
    FailClosed,
    Registry,
    build_registry,
    make_agent,
    required_capabilities,
    reserved_names,
)
from kernel.brain import Brain, Pins, servers
from kernel.context import CredentialResolver, RunContext
from kernel.control import Boundary
from kernel.effects import (
    ApprovalRequest,
    Choice,
    Decision,
    ToolCall,
    ToolFailure,
    ToolSpec,
)
from kernel.ids import RunScope, parent_scope
from kernel.ids import idempotency_key as kernel_idempotency_key
from kernel.pipeline import Extension
from kernel.ports import (
    EventSink,
    Finished,
    Host,
    HumanPort,
    ModelPort,
    Paused,
    RunStatus,
    ToolContext,
    ToolPort,
)
from ports.credentials import EnvCredentials
from ports.jsonschema import JsonSchemaValidator
from ports.mcp import MCPServer, MCPTools
from ports.model import PydanticAIModel
from ports.postgres import open_pool, postgres_destination
from ports.replay import (
    Diverged,
    MeteredHuman,
    MeteredModel,
    MeteredTools,
    RecordedDesk,
    RecordedPins,
    Recorder,
    ReplayModel,
    ReplayReport,
    ReplayTools,
    divergences,
    live_calls,
)
from runtimes.plain import PlainHost
from runtimes.wiring import Backend, Forks, HostBase

if TYPE_CHECKING:
    from ports.postgres import Pool
    from runtimes.langgraph import LangGraphHost

type AgentSource = Path | str | AgentFile | Brain | Agent

WORKSPACE_TOOLS = FILE_TOOLS | {APPLY_CHANGES}  # answered by WorkspaceExtension
MEMORY_TOOL_NAMES = frozenset(t.name for t in MEMORY_TOOLS)  # by MemoryExtension

_log = logging.getLogger(__name__)


def delegate_tool(agent: str) -> str:
    """The tool a markdown agent calls to run `agent`."""
    return f"ask_{agent}"


@dataclass
class _Built:
    source: str  # where the agent came from, for explain()
    added: tuple[Extension, ...] = ()
    file: AgentFile | None = None


def _capabilities(extensions: Sequence[Extension]) -> set[str]:
    return {capability for extension in extensions for capability in extension.provides}


class NoMemoryBlock(ValueError):
    """The named agent has no memory block."""


class Harness:
    def __init__(
        self,
        agents: Sequence[AgentSource],
        *,
        model: ModelPort,
        tools: Sequence[FunctionTool] = (),
        runtime: Literal["plain", "langgraph"] = "plain",
        home: Path | str = Path(".harness"),
        extensions: Mapping[str, Sequence[Extension]] | None = None,
        skills: Sequence[SkillSource] = (),
        human: HumanPort | None = None,
        observers: Sequence[Observer] = (),
        run_step_budget: int = 500,
        database: str | None = None,
        credentials: CredentialResolver = EnvCredentials(),  # noqa: B008
        mcp: Sequence[MCPServer] = (),
        inspection: RunContext | None = None,
        sandbox: SandboxBackend | None = None,
        memory: MemoryProvider | None = None,
        spend: Sequence[SpendLimit] = (),
        record_sinks: Sequence[RecordSink] = (),
        mcp_redirect_uri: str | None = None,
        mcp_require_write_approval: bool | None = None,
        real_data_audit: AuditSink | None = None,
        destination_uses: Sequence[DestinationUse] | None = None,
        masking_codes: StandInCodes | None = None,
        personal_sources: Sequence[PersonalSource] = (),
        erasure_stores: Mapping[str, EraseStore] | None = None,
    ):
        """`agents`: agent files, Brains and `make_agent` Agents, as parents or
        children. `tools`: the @tool functions agent files name. `extensions`:
        your own extensions per agent the layer builds, by name. `database`:
        None for <home>/harness.sqlite, or a "postgresql://" URL for every store
        and the checkpointer, on one connection pool the harness opens
        (`pool`) and `close()` closes. `credentials` resolves a run's secrets (K6); `mcp`
        lists the MCP servers agents name (P3). `inspection`: a run context whose
        credentials the build may use to list the servers that need them, for
        explain() and the name checks; it is not kept (ADR 0080). `sandbox` runs
        agents' sandboxes: None is DockerSandbox(), or E2BSandbox() for an agent
        whose file says `backend: e2b` (F7). `memory` is the memory provider
        agent files with `memory:` use: None is the built-in one on the
        Harness's database (F3). `spend`: limits
        per user and tenant, per UTC day and month, counted on this database's
        spend store and enforced before every model call (F8, #223). `record_sinks`
        get each finished run's record, redacted when an agent has `guardrails:
        {redact: true}`; a failing sink is logged and changes nothing (E1, #225).
        `mcp_redirect_uri`: where an MCP server's authorization server sends a
        user back when they connect a server with OAuth (`mcp.authorize`, S4).
        `mcp_require_write_approval` defaults to true on Postgres. The HTTP
        server requires approval for MCP writes on either backend.
        In real-data mode the deployment supplies an audit sink and declares
        every network origin its injected ports use (an empty sequence is
        an entirely local composition). Dynamic adapters also check the actual
        destination with DestinationPolicy before each outbound call.
        Supply `masking_codes` loaded from the deployment secret store and
        `personal_sources` for any sources bound to the registered tools.
        Bind persistent observer outputs, external memory and record sinks in
        `erasure_stores` under `traces`, `external_memory` and
        `external_run_records`, respectively. Each binding erases every
        destination in its group, including buffered output.
        """
        settings = load_settings()
        self.real_data_retention_days = settings.real_data_retention_days
        self.erasure_recheck_delay_s = settings.erasure_recheck_delay_s
        self._erasure_stores = dict(erasure_stores or {})
        self._has_external_observers = bool(observers)
        self._has_external_memory = memory is not None
        self.real_data_policy: DestinationPolicy | None = None
        self.masking: Masking | None = None
        sources = None
        declarations = {}
        if settings.real_data and not isinstance(self, _ReplayHarness):
            if real_data_audit is None or destination_uses is None:
                raise FailClosed(
                    "Real-data mode requires an audit sink and deployment destination declarations"
                )
            fixed = list(destination_uses)
            if database is not None:
                fixed.append(postgres_destination(database))
            policy = DestinationPolicy(
                settings.destination_allowlist, real_data_audit, fixed=fixed
            )
            if mcp or isinstance(model, PydanticAIModel):
                raise FailClosed(
                    "Real-data mode requires deployment adapters that check actual model and MCP destinations"
                )
            if masking_codes is None:
                raise FailClosed("Real-data mode requires a deployment masking key")
            sources = PersonalSources(personal_sources, masking_codes)
            functions = [
                *tools,
                *(
                    spec
                    for item in agents
                    if not isinstance(item, (Path, str, AgentFile))
                    for spec in (item.brain if isinstance(item, Agent) else item).tools
                    if isinstance(spec, FunctionTool)
                ),
            ]
            declarations = {spec.name: sources.declaration(spec) for spec in functions}
            self.masking = Masking(masking_codes, real_data_audit)
            model = MaskedModel(model, self.masking, declarations)
            if human is not None:
                human = MaskedHuman(human, self.masking)
            if memory is not None:
                memory = MaskedMemory(memory, self.masking)
            self.real_data_policy = policy
            observers = (*observers, AuditObserver(real_data_audit))
        home = Path(home)
        home.mkdir(parents=True, exist_ok=True)
        self.runtime, self.credentials = runtime, credentials
        self._model = model
        self._observers = tuple(observers)
        if database is not None and not database.startswith("postgresql://"):
            raise ValueError("database: None for <home>/harness.sqlite, or a URL")
        # Every store on one backend (ADR 0046).
        self.database: Path | str = database or home / "harness.sqlite"
        # One pool for the harness's life (#110, ADR 0085); closed by close(),
        # or when the harness is collected, so a failed build leaks none.
        self.pool: Pool | None = None if database is None else open_pool(database)
        self._closer = weakref.finalize(self, _close_pool, self.pool)
        stores = self._stores = Backend(self.database, pool=self.pool)
        mcp = [
            server.model_copy(
                update={
                    "safe_tools": settings.mcp_safe_tools.get(
                        server.name, server.safe_tools
                    )
                }
            )
            if "safe_tools" not in server.model_fields_set
            else server
            for server in mcp
        ]
        # MCP OAuth tokens (S4) live in the same database, on the same pool.
        self._mcp = MCPTools(
            mcp,
            credentials,
            tokens=stores.mcp_tokens if any(s.oauth for s in mcp) else None,
            redirect_uri=mcp_redirect_uri,
            require_write_approval=database is not None
            if mcp_require_write_approval is None
            else mcp_require_write_approval,
        )
        self._spend = SpendLimits(spend, stores.spend) if spend else None
        # One SandboxExtension per agent-file `sandbox:` setting (F7).
        self._sandbox_backend = sandbox
        self._memory = memory  # None: the built-in provider, opened when used (F3)
        self._sandboxes: dict[str, SandboxExtension] = {}
        ledger, approvals, outbox = stores.ledger, stores.approvals, stores.outbox
        self._pins, self._attempts = stores.pins, stores.attempts
        self._recordings = stores.recordings
        # What a replay rebuilds the agents from (E2).
        self._tools = list(tools)
        self._skill_sources = tuple(skills)
        library = SkillLibrary(skills) if skills else None
        self._library = library
        self._ledger = LedgerExtension(ledger)
        self._approvals = ApprovalsExtension(approvals)
        self._skills = SkillsExtension(library) if library else None

        loaded = [
            load_agent_file(Path(a)) if isinstance(a, (Path, str)) else a
            for a in agents
        ]
        loaded = [
            apply_defaults(item, settings) if isinstance(item, AgentFile) else item
            for item in loaded
        ]
        for file in loaded:
            if isinstance(file, AgentFile) and file.citations and file.data is None:
                raise ValueError(f"{file.path}: citations: strict needs data:")
        if self.masking is not None and any(
            isinstance(file, AgentFile)
            and (file.data is not None or file.sandbox is not None or file.client_tools)
            for file in loaded
        ):
            raise FailClosed(
                "Real-data mode requires declared adapters for data, sandbox and client tools"
            )
        _check_one_sandbox(loaded)
        # Agent files as this harness read them, so a replay runs the agents it
        # was built from even when a file changes on disk afterwards (E2).
        self._sources = [
            AgentFile.model_validate(item.model_dump())
            if isinstance(item, AgentFile)
            else item
            for item in loaded
        ]
        extensions = self._extensions = dict(extensions or {})
        unknown = extensions.keys() - {_name(a) for a in loaded}
        if unknown:
            raise ValueError(f"Extensions for agents not registered: {sorted(unknown)}")
        described = {_name(a): _description(a) for a in loaded}
        pool = {spec.name: spec for spec in tools}
        built: list[Agent] = []
        self._built: dict[str, _Built] = {}
        for item in loaded:
            name = _name(item)
            if isinstance(item, Agent):
                if name in extensions:
                    raise ValueError(
                        f"{name!r} is an explicit Agent: give make_agent its extensions"
                    )
                missing = self._mcp_policy(item.brain) - _capabilities(item.extensions)
                if missing:
                    raise FailClosed(
                        f"{name!r}: MCP servers require {', '.join(sorted(missing))}"
                    )
                built.append(item)
                self._built[name] = _Built("explicit Agent (make_agent)")
                continue
            options: dict[str, Any] = {}
            if isinstance(item, AgentFile):
                info = _Built(str(item.path), file=item)
                configs = _file_blocks(item)
                options = {
                    "max_steps": item.max_steps,
                    "max_cost_usd": item.max_cost_usd,
                }
                item = _markdown_brain(item, pool, described, configs)
            else:
                info = _Built(f"python brain {_qualname(type(item))}")
                compaction = getattr(item, "compaction", None)
                configs = (
                    {"compaction": compaction}
                    if isinstance(compaction, Compaction)
                    else {}
                )
            given = list(extensions.get(name, ()))
            have = _capabilities(given)
            blocks = self._blocks(info.file, configs, given, have)
            needed = list(self._required(item, have | _capabilities(blocks)))
            provided = have | _capabilities([*needed, *blocks])
            if info.file is not None:
                if "ledger" not in provided and any(
                    client_tool_mutates(name) for name in info.file.client_tools
                ):
                    needed.append(self._ledger)
                if info.file.client_tool_approval and "approvals" not in provided:
                    needed.append(self._approvals)
            info.added = (*needed, *blocks)
            if info.file is not None:
                options["timeout_s"] = info.file.timeout_s
            built.append(make_agent(item, extensions=(*info.added, *given), **options))
            self._built[name] = info
        if self.masking is not None:
            masking = MaskToolResults(self.masking, declarations)
            built = [
                replace(agent, extensions=(*agent.extensions, masking))
                for agent in built
            ]
        self.registry: Registry = build_registry(built, run_step_budget=run_step_budget)

        self.tool_port = _HarnessTools(
            [
                *tools,
                *(
                    spec
                    for agent in self.registry.agents.values()
                    for spec in agent.brain.tools
                    if isinstance(spec, FunctionTool)
                ),
            ],
            self._mcp,
            audit=None
            if self.real_data_policy is None
            else self.real_data_policy.audit,
            sources=sources,
        )
        if sources is not None:
            declarations.update(
                (spec.name, sources.declaration(spec))
                for spec in self.tool_port.tools.values()
            )
        for agent in self.registry.agents.values():
            _check_bindings(
                agent.brain, self.tool_port, _capabilities(agent.extensions)
            )

        self._mcp_details = self._inspect_mcp(inspection)
        self._check_mcp_names()
        self.outbox = Outbox(outbox)
        # Every run is recorded (E2). The live ports are metered so a replay can
        # count any call that reaches them (ADR 0039). Every run's timeline is
        # noted for the inspector (S8, ADR 0122).
        self._record_sinks = tuple(record_sinks)
        self._redactors = tuple(
            extension.redactor
            for agent in self.registry.agents.values()
            for extension in agent.extensions
            if isinstance(extension, GuardrailsExtension)
            and extension.redactor is not None
        )
        self._recorder = Recorder(
            self._recordings,
            model_cache=model.recording_cache
            if isinstance(model, PydanticAIModel)
            else None,
            redact=bool(self._redactors),
            real_data=self.masking is not None,
            completed=self._export_record if self._record_sinks else None,
        )
        self.host: Host = self._host(
            runtime,
            model=MeteredModel(model),
            tools=MeteredTools(self.tool_port),
            human=None if human is None else MeteredHuman(human),
            observers=[
                *self._observers,
                self._recorder,
                TimelineObserver(stores.timeline),
            ],
        )
        if isinstance(self.host, PlainHost):
            self._recorder.plain_stamps = stores.stamps
        # From here the pool lives as long as the host, which the harness holds:
        # a caller may keep only `harness.host`, as a worker does (S7, DB11).
        self._closer.detach()
        self._closer = weakref.finalize(self.host, _close_pool, self.pool)
        if self.real_data_policy is not None:
            self.real_data_policy.audit.emit(AuditEvent("settings_changed"))

    def require_mcp_write_approval(self) -> None:
        """Enable the production policy before serving HTTP requests."""
        for agent in self.registry.agents.values():
            if servers(agent.brain) and "approvals" not in _capabilities(
                agent.extensions
            ):
                raise FailClosed(f"{agent.brain.name!r}: MCP servers require approvals")
        self._mcp.require_write_approval = True
        for name, details in self._mcp_details.items():
            safe = self._mcp.servers[name].safe_tools
            for tool, policy in details["tools"].items():
                if policy["risk"] != "read" and tool not in safe:
                    policy["approval"] = True

    def server_tool_names(self, agent: str) -> set[str]:
        """Names the agent already owns, including known MCP tools."""
        configured = self.registry.agents[agent]
        names = reserved_names(configured.brain)
        for extension in configured.extensions:
            names.update(tool.name for tool in getattr(extension, "native_tools", ()))
        for server in servers(configured.brain):
            names.update(self._mcp_details.get(server, {}).get("tools", {}))
        return names

    def client_tool_policy(self, agent: str) -> tuple[set[str], float, bool]:
        file = self._built[agent].file
        if file is None:
            return set(), 600, False
        return (
            set(file.client_tools),
            file.client_tool_timeout_s,
            file.client_tool_approval,
        )

    def configure_spend(self, limits: Sequence[SpendLimit]) -> None:
        """Apply server policy before serving runs."""
        if not isinstance(self.host, HostBase):
            raise ValueError("This host does not support server spend configuration")
        self._spend = SpendLimits(limits, self._stores.spend) if limits else None
        self.host.spend = self._spend

    def close(self) -> None:
        """Close the harness's Postgres pool, if it has one; once is enough,
        and a second call does nothing. A run in progress loses its database."""
        close = getattr(self.host, "close", None)
        if close is not None:
            close()
        self._closer()

    @property
    def mcp(self) -> MCPTools:
        """The MCP servers agents name; a user connects one with OAuth through
        `mcp.authorize` and `mcp.complete` (S4, ADR 0119)."""
        return self._mcp

    def _host(
        self,
        runtime: str | Callable[..., Host],
        *,
        model: ModelPort,
        tools: ToolPort,
        human: HumanPort | None,
        observers: Sequence[Observer],
        pinner: Pinner | None = None,
    ) -> Host:
        """The host for `runtime`, a name or a host class, over this harness's
        registry and stores."""
        host_class: Callable[..., Host]
        if not isinstance(runtime, str):
            host_class = runtime
        elif runtime == "plain":
            host_class = PlainHost
        elif runtime == "langgraph":
            from runtimes.langgraph import LangGraphHost

            host_class = LangGraphHost
        else:
            raise ValueError(f"Unknown runtime {runtime!r}: plain or langgraph")
        library = self._library
        if pinner is None:
            pinner = Pinner(library, self._pins, mcp=self._mcp)
        # PlainHost keeps its execution in process, so only LangGraph takes the pool.
        shared: dict[str, Any] = (
            {"pool": self.pool}
            if runtime == "langgraph" and self.pool is not None
            else {}
        )
        sink: EventSink | None = None
        try:
            from ports.agui import AgUiSink
        except MissingExtra:
            # Replay binds its arguments with partial around a PlainHost subclass.
            host_type = (
                host_class.func if isinstance(host_class, partial) else host_class
            )
            if not (isinstance(host_type, type) and issubclass(host_type, PlainHost)):
                raise
        else:
            sink = AgUiSink(self.outbox)
        return host_class(
            self.registry,
            model=model,
            tools=tools,
            human=human,
            sink=sink,
            validator=JsonSchemaValidator(),
            pinner=pinner,
            attempts=self._attempts,
            observers=observers,
            database=self.database,
            credentials=self.credentials,
            **shared,
            **({} if self._spend is None else {"spend": self._spend}),
        )

    @classmethod
    def from_dir(
        cls,
        folder: Path | str,
        *,
        agents: Sequence[AgentSource] = (),
        **options: Any,
    ) -> Harness:
        """Every `*.md` in `folder`, then `agents`, which replace files of their name.

        `<folder>/mcp.yaml` maps server names to `MCPServer` fields; servers in
        `mcp=` replace its entries of their name (P3).
        """
        settings = load_settings()
        options.setdefault("run_step_budget", settings.run_step_budget)
        options.setdefault("spend", settings.spend)
        manifest = Path(folder) / "mcp.yaml"
        if manifest.exists():
            given = list(options.get("mcp", ()))
            replaced = {server.name for server in given}
            listed = [s for s in _mcp_yaml(manifest) if s.name not in replaced]
            options["mcp"] = [*listed, *given]
        named = {_name(a) for a in agents}
        files = [p for p in sorted(Path(folder).glob("*.md")) if p.stem not in named]
        return cls([*files, *agents], **options)

    async def run(
        self,
        agent: str,
        task: RunTask,
        *,
        thread: str | None = None,
        max_cost_usd: float | None = None,
        context: RunContext | None = None,
        timeout_s: float | None = None,
        fresh: bool = False,
    ) -> RunStatus:
        """Start `agent` on `task` in `thread`, a fresh one when None.

        `max_cost_usd` caps the run's model spend; the agent's own cap, if tighter,
        wins (K11). `context` is who the run acts for (K6), saved with the run and
        never re-supplied on resume; None is RunContext(). Its `budget_usd` is a
        third cap: the tightest of the three applies. `timeout_s` stops the run
        like a cancel, error "timeout"; the agent file's own, if tighter, wins (K10).
        `fresh` starts without carrying state from the thread's previous run.
        A memory scope the context lacks the ids for raises FailClosed before
        anything runs (F3).
        """
        if thread is not None:
            self._stores.require_start_tenant(thread, context or RunContext())
        task = self.mask_input(task)
        await self.prepare_start(agent, task, context)
        thread = thread or str(uuid4())
        if not isinstance(task, str):
            status = await cast("PlainHost | LangGraphHost", self.host).start(
                thread,
                agent,
                task,
                max_cost_usd=max_cost_usd,
                context=context,
                timeout_s=timeout_s,
                fresh=fresh,
            )
            await self._release(thread, status)
            return status
        status = await self.host.start(
            thread,
            agent,
            task,
            max_cost_usd=max_cost_usd,
            context=context,
            timeout_s=timeout_s,
            fresh=fresh,
        )
        await self._release(thread, status)
        return status

    def mask_input[T: JsonValue](self, value: T, *, run_id: str | None = None) -> T:
        if self.masking is None:
            return value
        return self.masking.mask(value, run_id=run_id)

    async def prepare_start(
        self, agent: str, task: RunTask, context: RunContext | None
    ) -> None:
        """Check start input and run housekeeping before inline or queued admission."""
        self._check_memory(agent, context or RunContext())
        if self._spend is not None:
            self._spend.validate_context(context or RunContext())
        await self._sweep()
        if not isinstance(user_task(task), str):
            if not callable(
                getattr(self.registry.agents[agent].brain, "attach_start_message", None)
            ):
                raise ValueError("This brain does not accept a structured user message")
            if not isinstance(self.host, PlainHost):
                from runtimes.langgraph import LangGraphHost

                if not isinstance(self.host, LangGraphHost):
                    raise ValueError(
                        "This runtime does not accept a structured user message"
                    )

    async def resume(
        self,
        run: Paused | str,
        answers: Mapping[str, Decision | Choice],
        *,
        accept_new_version: bool = False,
    ) -> RunStatus:
        """Continue a paused run (LangGraph), given its `Paused` status or its thread.

        A new Harness on the same `home` resumes it too, in another process. A
        changed model or tool schema raises `VersionChanged` unless
        `accept_new_version` (K9).
        """
        thread = run.requests[0].scope.thread_id if isinstance(run, Paused) else run
        if self.masking is not None:
            # Preserve PauseAnswers' run/sequence binding when the server supplies it.
            given = copy(answers) if isinstance(answers, dict) else dict(answers)
            given.update(mask_answers(self.masking, answers))
            answers = given
        status = await self.host.resume(
            thread, answers, accept_new_version=accept_new_version
        )
        await self._release(thread, status)
        return status

    async def fork(
        self, thread: str, *, from_step: int, into: str | None = None
    ) -> RunStatus:
        """A new run on thread `into` (a fresh one when None) from the first
        `from_step` turns of `thread`'s latest run, the rest live on this
        harness's agents (S8, ADR 0088): `Host.fork`.

        The fork acts for the source run's context, reuses the source's saved
        steps or recording up to the root agent's turn `from_step` without
        calling anything again, and records its source for the inspector. A
        paused run forked from its last step asks its open questions again in
        the fork. `thread` is left as it was.
        """
        into = into or str(uuid4())
        await self._sweep()
        host = cast(Forks, self.host)
        status = await host.fork(thread, from_step=from_step, into=into)
        await self._release(into, status)
        return status

    async def fork_for(
        self, thread: str, *, from_step: int, into: str, principal: ForkPrincipal
    ) -> RunStatus:
        """Fork only if the selected source acts for the authenticated principal."""
        await self._sweep()
        host = cast(Forks, self.host)
        status = await host.fork_for(
            thread, from_step=from_step, into=into, principal=principal
        )
        await self._release(into, status)
        return status

    def trace_id(self, thread_id: str, run_id: str) -> str | None:
        """The trace id saved with the run when it started (P4, ADR 0061), as
        its spans carry it; None for a run this thread never saved, or on a
        host that saves nothing (PlainHost)."""
        saved = getattr(self.host, "trace_id", None)
        return None if saved is None else saved(thread_id, run_id)

    async def replay(
        self, run_id: str, *, change: Sequence[AgentSource] = ()
    ) -> ReplayReport:
        """Re-run a recorded run on a fresh thread from its recording (E2).

        `change`: agents that replace the recorded ones by name, as in
        `from_dir(agents=...)`; the replay stops at the first effect whose request
        differs and reports its path.

        The replay runs on a PlainHost of its own, over agents rebuilt from this
        harness's sources, with stores in a temporary directory: it writes nothing
        to `home`, is not recorded, and your observers don't see it. It acts for
        the run's recorded context, and each of its questions settles as the
        run's did (ADR 0080). A run that continued its thread starts from the
        state it recorded continuing, through the current brain's
        `continue_thread` (ADR 0095). Of the extensions you passed by agent
        name, only the pure hooks run (ADR 0044).
        """
        started = self._recordings.started(run_id)
        if started is None:
            raise ValueError(
                f"There is no recorded run {run_id!r} in {_shown(self.database)}"
            )
        replaced = {_name(a): a for a in change}
        legacy_thresholds = {
            path
            for path, stamps in self._stores.stamps.for_run(
                started.thread_id, run_id
            ).items()
            if stamps[0].state_version < 4 and stamps[0].agent not in replaced
        }
        sources = [*(a for a in self._sources if _name(a) not in replaced), *change]
        extensions = {  # an explicit Agent brings its own
            name: [_replayed(extension) for extension in given]
            for name, given in self._extensions.items()
            if not isinstance(replaced.get(name), Agent)
        }
        model = ReplayModel(self._recordings, run_id)
        tools = ReplayTools(self._recordings, run_id)
        desk = RecordedDesk(self._recordings.decisions(run_id))
        with (
            tempfile.TemporaryDirectory(prefix="harness-replay-") as scratch,
            live_calls() as counted,
            divergences() as first_divergence,
        ):
            replica = _ReplayHarness(
                sources,
                model=model,
                tools=self._tools,
                home=scratch,
                extensions=extensions,
                skills=self._skill_sources,
                run_step_budget=self.registry.run_step_budget,
                mcp=tuple(self._mcp.servers.values()),
            )
            pinner = None
            if replica._library is not None or replica._mcp.servers:
                pinner = RecordedPins(
                    replica._library,
                    replica._pins,
                    recorded=self._pins,
                    thread_id=started.thread_id,
                    run_id=run_id,
                )
            host = replica._host(
                partial(
                    _ReplayHost,
                    desk=desk,
                    previous=started.previous,
                    boundaries=self._recordings.boundaries(started.thread_id, run_id),
                    legacy_thresholds=legacy_thresholds,
                ),
                model=model,
                tools=tools,
                human=None,  # the desk settles every ask
                observers=(),
                pinner=pinner,
            )
            status = None
            with contextlib.suppress(Diverged):
                status = await cast(PlainHost, host).start(
                    str(uuid4()),
                    started.agent,
                    started.task,
                    max_cost_usd=started.max_cost_usd,
                    context=started.context,
                )
            diverged = first_divergence()
            if diverged is not None:
                return ReplayReport(
                    result=None, first_divergence=diverged, live_calls=counted()
                )
        if not isinstance(status, Finished):
            raise AssertionError("PlainHost never pauses")
        return ReplayReport(
            result=status.result, first_divergence=None, live_calls=counted()
        )

    def erase_reader(
        self, tenant_id: str, identifier: str, *, now: float | None = None
    ) -> ErasureReceipt:
        """Erase a reader after the server has verified the deployment admin."""
        if self.masking is None:
            raise ErasureUnavailable("Erasure requires real-data mode")
        if not identifier.strip() or self.masking.codes.is_code(identifier):
            raise ValueError("A real identifier is required")
        return self._erasure_job().erase(
            tenant_id,
            self.masking.codes.code_for(identifier),
            now=time.time() if now is None else now,
            delay=self.erasure_recheck_delay_s,
        )

    def recheck_erasures(self, tenant_id: str, *, now: float) -> list[ErasureReceipt]:
        policy = self.real_data_policy
        if policy is None:
            raise ErasureUnavailable("Erasure requires real-data mode")
        return ErasureJob(
            self._stores.erasure, self._erasure_stores, audit=policy.audit
        ).recheck(tenant_id, now=now)

    def _erasure_job(self) -> ErasureJob:
        policy = self.real_data_policy
        if policy is None:
            raise ErasureUnavailable("Erasure requires real-data mode")

        from runtimes.langgraph import LangGraphStores

        stores = LangGraphStores(self.database, pool=self.pool).erase_stores()
        addons = self._erasure_stores
        if stores.keys() & addons.keys():
            raise ErasureUnavailable("An add-on uses a built-in erasure store name")
        if self._has_external_memory and "external_memory" not in addons:
            raise ErasureUnavailable("The memory provider needs an erasure binding")
        if self._record_sinks and "external_run_records" not in addons:
            raise ErasureUnavailable("The record sinks need an erasure binding")
        if self._has_external_observers and "traces" not in addons:
            raise TraceErasureUnwired("Trace erasure is not wired for this deployment")
        stores["traces"] = Eraser(lambda tenant, code: 0)
        stores.update(addons)
        return ErasureJob(self._stores.erasure, stores, audit=policy.audit)

    def save_eval_case(self, tenant_id: str, thread_id: str, run_id: str) -> str:
        if self.masking is None or self._stores.owners.owner(thread_id) != tenant_id:
            raise ValueError("No eligible run")
        threads = self._stores.retention_threads
        fence = threads.acquire(thread_id)
        try:
            with fenced(fence):
                started = self._recordings.started(run_id)
                if (
                    started is None
                    or started.thread_id != thread_id
                    or started.finished is None
                    or not started.real_data
                ):
                    raise ValueError("No eligible run")
                record = self.record(run_id).model_copy(
                    update={"user_id": None, "tenant_id": None, "trace_id": None}
                )
                masked = RunRecord.model_validate(
                    self.masking.mask(record.model_dump(mode="json"), run_id=run_id)
                )
                saved = SavedEvalCase(
                    case=Case(
                        case_id=run_id,
                        task=str(
                            self.masking.mask(task_text(started.task), run_id=run_id)
                        ),
                        expected=masked.answer,
                        environment=Environment(),
                        tags=["masked-run"],
                    ),
                    record=masked,
                )
                self._stores.erasure.save_eval(
                    tenant_id, run_id, saved.model_dump_json()
                )
                return run_id
        finally:
            threads.release(fence)

    def saved_eval_case(self, tenant_id: str, case_id: str) -> SavedEvalCase | None:
        payload = self._stores.erasure.eval_case(tenant_id, case_id)
        return None if payload is None else SavedEvalCase.model_validate_json(payload)

    def record(self, run_id: str) -> RunRecord:
        """The run's record (E1, #225, ADR 0116), built from what it saved (the
        recordings, the ledger and the version stamps); redacted when the Harness
        has a redactor (`guardrails: {redact: true}`)."""
        started = self._recordings.started(run_id)
        if started is None:
            raise ValueError(f"There is no recorded run {run_id!r}")
        if started.finished is None:
            raise ValueError(f"Run {run_id!r} has no recorded finish")
        stamps = self._stores.stamps.for_run(started.thread_id, run_id)
        scope = RunScope(thread_id=started.thread_id, run_id=run_id, path=())
        redactors = self._redactors
        if not redactors and started.redact:
            from ports.harness import HarnessRedactor

            redactors = (HarnessRedactor(),)
        return build_record(
            started.model_copy(update={"task": user_task(started.task)}),
            started.finished,
            self._recordings.effects(run_id),
            merge([started.finished.side_effects, self._ledger.side_effects(scope)]),
            [stamp for path in sorted(stamps) for stamp in stamps[path]],
            redactors,
        )

    def _export_record(self, run_id: str) -> None:
        record = self.record(run_id)
        for sink in self._record_sinks:
            try:
                sink.export(record.model_copy(deep=True))
            except Exception as error:
                _log.warning(
                    "Run record sink failed for %s (%s)", run_id, type(error).__name__
                )

    @property
    def memory(self) -> MemoryProvider:
        """The memory provider agent files with `memory:` use (F3): the one
        given, or the built-in one on this Harness's database."""
        if self._memory is None:
            from ports.harness import HarnessMemory

            provider = HarnessMemory(self.database)
            self._memory = (
                provider
                if self.masking is None
                else MaskedMemory(provider, self.masking)
            )
        return self._memory

    async def forget(
        self, agent: str, key: str, *, context: RunContext, idempotency_key: str
    ) -> None:
        """Delete the memory `key` from the scope `agent` reads under `context`
        (F3). The model has no forget tool: a host or the run API calls this.
        It goes through the ledger as a write (invariant 6), keyed by the scope,
        the memory and the caller's `idempotency_key`: the same request again
        deletes nothing more, and one a kill interrupted is sent again, which
        the provider makes harmless."""
        block = self._memory_block(agent)
        scope = block.scope_for(context, agent)
        where = RunScope(
            thread_id=f"memory:{scope}", run_id=idempotency_key, path=(f"forget:{key}",)
        )
        ctx = ToolContext(
            scope=where,
            idempotency_key=kernel_idempotency_key(where),
            attempt=1,
            spec=_FORGET,
            run_context=context,
        )
        call = ToolCall(id=where.path[-1], name=_FORGET.name, args={"key": key})
        await self._ledger.wrap_tools(_Forget(block.provider, scope)).run(call, ctx)

    def _memory_block(self, agent: str) -> MemoryExtension:
        found = self.registry.agents.get(agent)
        blocks = [
            e
            for e in (found.extensions if found else ())
            if isinstance(e, MemoryExtension)
        ]
        if not blocks:
            raise NoMemoryBlock(f"{agent!r} has no memory block")
        return blocks[0]

    def _check_memory(self, agent: str, context: RunContext) -> None:
        """Fail closed before any effect when the run's context lacks the ids
        a memory scope of the agent, or of an agent it can delegate to, needs
        (invariant 9, ADR 0077)."""
        seen: set[str] = set()
        todo = [agent]
        while todo:
            name = todo.pop()
            found = self.registry.agents.get(name)
            if found is None or name in seen:
                continue
            seen.add(name)
            for extension in found.extensions:
                if isinstance(extension, MemoryExtension):
                    extension.scope_for(context, name)
            todo.extend(found.brain.delegates.values())

    @staticmethod
    def approve(
        request: ApprovalRequest,
        approver: str,
        *,
        approved: bool = True,
        message: str | None = None,
    ) -> Decision:
        """The decision for one paused request, bound to its arguments' hash (C2)."""
        return Decision(
            approved=approved,
            args_hash=request.args_hash,
            approver=approver,
            message=message,
        )

    def _required(self, brain: Brain, have: set[str]) -> list[Any]:
        """The extensions `brain` needs that its other extensions don't provide."""
        needed = required_capabilities(brain.tools) | self._mcp_policy(brain)
        if servers(brain):
            needed |= {
                "approvals"
            }  # the server can enable approval for discovered writes
        if any(t.name == ASK_USER for t in getattr(brain, "model_tools", ()) or ()):
            needed |= {"approvals"}  # a question's answer is saved there (F9)
        needed -= have
        added: list[Any] = [self._ledger] if "ledger" in needed else []
        if "approvals" in needed:
            added.append(self._approvals)
        if "skills" not in have and brain.skills:
            if self._skills is None:
                raise ValueError(
                    f"{brain.name!r} has skills: pass Harness(skills=[SkillSource(...)])"
                )
            added.append(self._skills)
        if "permissions" not in have:
            added.append(PermissionsExtension(brain.tools, servers=servers(brain)))
        return added

    def _blocks(
        self,
        file: AgentFile | None,
        configs: Mapping[str, Any],
        given: Sequence[Extension],
        have: set[str],
    ) -> list[Any]:
        """Build the enabled defaults in pipeline order."""
        defaults = {
            name: config for name, config in configs.items() if name not in have
        }
        added: list[Any] = []
        if (data := defaults.get("data")) is not None:
            from ports.duckdb import DuckDBEngine

            assert file is not None
            folder = file.path.parent
            metrics = (
                () if data.metrics is None else load_metrics(folder / data.metrics)
            )
            engine = DuckDBEngine(folder / data.files)
            added.append(
                DataExtension(
                    engine, metrics, max_rows=data.max_rows, timeout_s=data.timeout_s
                )
            )
        if (compaction := defaults.get("compaction")) is not None:
            from ports.harness import harness_trims

            settings = compaction.model_dump()
            added.append(
                CompactionExtension(**settings, trim=harness_trims(compaction.trims))
            )
        if outputs := defaults.get("outputs"):
            from ports.harness import harness_limits

            sizes = outputs.model_dump()
            files, cut = self._stores.run_files, harness_limits(**sizes)
            added.append(LargeOutputsExtension(files, **sizes, cut=cut))
        if (config := defaults.get("sandbox")) is not None:
            sandbox = self._sandbox(config)
            added.extend((sandbox, sandbox.reattach))
        if defaults.get("workspace"):
            from ports.harness import HarnessFileSystem

            assert file is not None
            sandbox = next(
                (e for e in (*added, *given) if isinstance(e, SandboxExtension)), None
            )
            if sandbox is None:
                raise ValueError(f"{file.path}: workspace: needs sandbox:")
            folder, max_bytes = _workspace(file)
            workspace = WorkspaceExtension(
                folder,
                sandbox=sandbox,
                files=HarnessFileSystem.in_sandbox,
                approvals=self._approvals.store,
                max_bytes=max_bytes,
            )
            added.extend((workspace, workspace.copy_in))
        guardrails = configs.get("guardrails")
        if (memory := defaults.get("memory")) is not None:
            added.append(
                MemoryExtension(
                    self.memory, scope=memory.scope, recall_limit=memory.recall_limit
                )
            )
        if guardrails and "guardrails" not in have:
            from ports.harness import HarnessInjectionCheck, HarnessRedactor

            # Last so outputs are redacted before being cut and saved (ADR 0109).
            injection = guardrails.injection
            extension = GuardrailsExtension(
                redactor=HarnessRedactor() if guardrails.redact else None,
                injection=None if injection == "off" else HarnessInjectionCheck(),
                on_injection="replace" if injection == "replace" else "warn",
            )
            added.append(extension)
        return added

    def _sandbox(self, config: SandboxConfig) -> SandboxExtension:
        """The SandboxExtension for an agent file's `sandbox:`: one per setting,
        shared by the agents that name it."""
        key = config.model_dump_json()
        extension = self._sandboxes.get(key)
        if extension is None:
            extension = self._sandboxes[key] = SandboxExtension(
                self._sandbox_backend or self._default_sandbox(config),
                self._stores.sandboxes,
                image=config.image,
                network=config.network,
                ttl_s=config.ttl_s,
            )
            if config.backend == "os" and self.real_data_policy is None:
                extension.audit = self._stores.audit
        return extension

    def _default_sandbox(self, config: SandboxConfig) -> SandboxBackend:
        """`Harness(sandbox=None)`: Docker, or E2B for `backend: e2b`; agents that
        name the same backend and image share one."""
        if self.real_data_policy is not None:
            raise FailClosed("Real-data mode requires a deployment sandbox adapter")
        if config.backend == "os":
            from ports.os_sandbox import OsSandbox

            return OsSandbox(
                allowed_domains=config.allowed_domains if config.network else ()
            )
        try:
            from ports.harness import DockerSandbox, E2BSandbox
        except MissingExtra as error:
            raise MissingExtra("sandbox") from error

        kind = E2BSandbox if config.backend == "e2b" else DockerSandbox
        for extension in self._sandboxes.values():
            if isinstance(extension.backend, kind) and extension.image == config.image:
                return extension.backend
        if kind is E2BSandbox:
            return E2BSandbox(template=config.image)
        return DockerSandbox(image=config.image)

    def _sandbox_backends(self) -> list[SandboxBackend]:
        unique = {id(e.backend): e.backend for e in self._sandboxes.values()}
        return list(unique.values())

    async def _sweep(self) -> None:
        """Delete sandboxes past their `ttl_s` on this Harness's backends (F7).
        A failure leaves them tracked for the next sweep; the run goes on."""
        for backend in self._sandbox_backends():
            await sweep(backend, self._stores.sandboxes, now=time.time())

    async def _release(self, thread: str, status: RunStatus) -> None:
        """A finished run's sandbox is deleted (F7). A failure leaves it tracked,
        for the sweep, and never hides the run's result."""
        if not isinstance(status, Finished):
            return
        for backend in self._sandbox_backends():
            try:
                await release(backend, self._stores.sandboxes, thread, status.run_id)
            except Exception:
                _log.warning("Sandbox delete failed; the sweep retries", exc_info=True)

    def _mcp_policy(self, brain: Brain) -> frozenset[str]:
        """What `brain`'s MCP servers need: a ledger, and approvals when a tool's
        config asks for them."""
        names = servers(brain)
        unknown = set(names) - self._mcp.servers.keys()
        if unknown:
            raise FailClosed(f"{brain.name!r}: unknown MCP servers {sorted(unknown)}")
        approval = (bool(names) and self._mcp.require_write_approval) or any(
            config.approval
            for name in names
            for config in self._mcp.servers[name].tools.values()
        )
        return required_capabilities((), names) | ({"approvals"} if approval else set())

    def _inspect_mcp(self, inspection: RunContext | None) -> dict[str, Any]:
        """Read the catalogues for build-time checks and explain(): the public
        ones, and with an inspection context those that need credentials too."""
        names = dict.fromkeys(
            name
            for agent in self.registry.agents.values()
            for name in servers(agent.brain)
        )
        if not names:
            return {}

        async def inspect() -> dict[str, Any]:
            async def describe(name: str) -> tuple[str, dict]:
                server = self._mcp.servers[name]
                tools = {}
                # Without an inspection context a private catalogue (secrets or
                # OAuth) is fetched only by the pin step, for its run's user.
                if inspection is not None or not (server.credentials or server.oauth):
                    try:
                        listing = await self._mcp.describe(
                            name, inspection or RunContext()
                        )
                    except ToolFailure as failure:
                        if failure.kind != "retryable":
                            raise
                    else:
                        for spec, hints in listing:
                            if spec.name in tools:
                                raise FailClosed(
                                    f"MCP tool name {spec.name!r} used twice"
                                )
                            tools[spec.name] = {
                                "risk": spec.risk,
                                "idempotent": spec.idempotent,
                                "approval": spec.requires_approval,
                                "annotations": hints,
                            }
                for tool, config in server.tools.items():
                    tools.setdefault(tool, {**config.model_dump(), "annotations": {}})
                return name, {"transport": server.transport, "tools": tools}

            return dict(await asyncio.gather(*(describe(name) for name in names)))

        # Harness has a synchronous constructor, including when called by an
        # async application. The inspection owns its loop and its connections.
        with ThreadPoolExecutor(max_workers=1) as worker:
            return worker.submit(lambda: asyncio.run(inspect())).result()

    def _check_mcp_names(self) -> None:
        owners = dict.fromkeys(self.tool_port.tools, "@tool")
        for server, listing in self._mcp_details.items():
            for tool in listing["tools"]:
                if tool in owners:
                    raise FailClosed(
                        f"MCP tool name {tool!r} used by {server!r} and {owners[tool]!r}"
                    )
                owners[tool] = server
        for agent in self.registry.agents.values():
            reserved = reserved_names(agent.brain)
            for server in servers(agent.brain):
                overlap = (
                    reserved & self._mcp_details.get(server, {}).get("tools", {}).keys()
                )
                if overlap:
                    raise FailClosed(
                        f"{agent.brain.name!r}: tool names used twice: {sorted(overlap)}"
                    )

    def explain(self) -> dict[str, Any]:
        """What each agent runs with, as JSON: everything the layer generated."""
        agents = {}
        for name, agent in self.registry.agents.items():
            info, brain = self._built[name], agent.brain
            model_tools = getattr(brain, "model_tools", None)
            settings = getattr(brain, "settings", None) or {}
            agents[name] = {
                "source": info.source,
                "brain": _qualname(type(brain)),
                "description": _description(brain),
                "max_steps": agent.max_steps,
                "extensions": [
                    {
                        "type": type(e).__name__,
                        "provides": sorted(e.provides),
                        "added_by": "harness"
                        if any(e is a for a in info.added)
                        else "you",
                    }
                    for e in agent.extensions
                ],
                "tools": [t.model_dump(mode="json") for t in brain.tools],
                "model_tools": None
                if model_tools is None
                else [t.model_dump(mode="json") for t in model_tools],
                "delegates": dict(brain.delegates),
                "skills": list(brain.skills),
                "mcp": list(servers(brain)),
                "prompt": getattr(brain, "prompt", None),
                "prompt_hash": info.file.prompts.hash if info.file else None,
                "model": settings.get("model") or (info.file and info.file.model),
            }
        return {
            "runtime": self.runtime,
            "database": _shown(self.database),
            "run_step_budget": self.registry.run_step_budget,
            "tool_port": {n: _qualname(t.fn) for n, t in self.tool_port.tools.items()},
            "agents": agents,
            "mcp": self._mcp_details,
        }


def _shown(database: Path | str) -> str:
    """`database` as explain() and errors show it: a URL without its password."""
    parts = urlsplit(str(database))
    if parts.password is None:
        return str(database)
    host = parts.netloc.rpartition("@")[2]
    return urlunsplit(parts._replace(netloc=f"{parts.username}:***@{host}"))


def _mcp_yaml(path: Path) -> list[MCPServer]:
    """`<folder>/mcp.yaml`: server name -> its `MCPServer` fields (P3)."""
    servers = []
    declared = yaml_mapping(path.read_text(encoding="utf-8"), document=str(path))
    for name, fields in declared.items():
        if not isinstance(fields, dict):
            raise ValueError(f"{path}: MCP server {name!r} must be a mapping")
        if fields.get("name", name) != name:
            raise ValueError(f"{path}: server {name!r} names itself {fields['name']!r}")
        servers.append(MCPServer.model_validate({**fields, "name": name}))
    return servers


class _ReplayHost(PlainHost):
    """A replay's host: every ask settles from the recording (ADR 0080), and
    the run continues the state it recorded continuing, if any (ADR 0095)."""

    replaying = True

    def __init__(
        self,
        registry: Registry,
        *,
        desk: ApprovalDesk,
        boundaries: dict[tuple[str, ...], Boundary],
        previous: dict[str, JsonValue] | None,
        legacy_thresholds: set[tuple[str, ...]],
        **options: Any,
    ):
        self.desk, self.previous, self.boundaries = desk, previous, boundaries
        self.legacy_thresholds = legacy_thresholds
        super().__init__(registry, **options)

    async def _version(
        self,
        scope: RunScope,
        agent: Agent,
        task: RunTask,
        pins: Pins,
        previous: Mapping[str, JsonValue] | None,
    ) -> dict[str, JsonValue]:
        state = await super()._version(scope, agent, task, pins, previous)
        if (
            isinstance(agent.brain, ToolLoopBrain)
            and parent_scope(scope).path in self.legacy_thresholds
        ):
            state["legacy_threshold"] = True
        return state

    def _boundary(
        self, scope: RunScope, kinds: frozenset[str], finish: bool
    ) -> Boundary:
        return self.boundaries.get(scope.path, Boundary())

    def _desk(self, agent: Agent) -> ApprovalDesk:
        return self.desk

    def _previous(
        self, thread_id: str, agent: str, context: RunContext
    ) -> dict[str, JsonValue] | None:
        return self.previous


def _close_pool(pool: Pool | None) -> None:
    if pool is not None:
        pool.close()


class _ReplayHarness(Harness):
    def _inspect_mcp(self, inspection: RunContext | None) -> dict[str, Any]:
        return {}  # replay uses only the recorded catalogues

    def _blocks(
        self,
        file: AgentFile | None,
        configs: Mapping[str, Any],
        given: Sequence[Extension],
        have: set[str],
    ) -> list[Any]:
        # The recording holds each tool's result after the blocks' wrappers: a
        # shortened output, and what each read_output returned (F5). A block
        # still provides its capability, so its tools pass the build's checks.
        replayed = []
        for block in super()._blocks(file, configs, given, have):
            hooks = _replayed(block)
            hooks.provides = block.provides
            replayed.append(hooks)
        return replayed


class _HarnessTools(FunctionTools):
    def __init__(
        self,
        tools: Sequence[FunctionTool],
        mcp: MCPTools,
        *,
        audit: AuditSink | None,
        sources: PersonalSources | None,
    ):
        super().__init__(tools)
        self.mcp = mcp
        self.audit = audit
        self.sources = sources

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        if ctx.mcp_server is not None:
            return await self.mcp.run(call, ctx)
        if self.audit is not None and call.name in self.tools:
            self.audit.emit(
                AuditEvent("tool_touched", tool=call.name, run_id=ctx.scope.run_id)
            )
        spec = self.tools.get(call.name)
        if self.sources is None or spec is None:
            return await super().run(call, ctx)
        resolved = await self.sources.resolve(spec, call, ctx)
        try:
            return await spec.invoke(resolved, ctx)
        except ToolFailure as error:
            # Adapter failures can contain request fragments, including resolved values.
            raise ToolFailure(
                error.kind,
                "Tool adapter rejected the call",
                nothing_sent=error.nothing_sent,
            ) from None
        except TimeoutError:
            raise TimeoutError from None
        except Exception:
            kind = "permanent" if spec.risk == "read" else "unknown_outcome"
            raise ToolFailure(kind, "Tool adapter failed") from None


class _PureHooks:
    """An extension as a replay runs it: its pure hooks, `check` and `model_view`.

    Its port wrappers would wrap the replay ports, under results the recording
    already holds after them, and could do I/O. The harness adds its own ledger
    and approvals in the replay's scratch stores. The pure compaction view
    keeps its capability so the brain uses it for the threshold estimate.
    """

    def __init__(self, extension: Extension):
        self.stage = extension.stage
        self.provides = extension.provides & {"compaction"}
        for hook in ("check", "model_view"):
            if hasattr(extension, hook):
                setattr(self, hook, getattr(extension, hook))


def _replayed(extension: Extension) -> Any:
    """`extension` as a replay runs it: without port wrappers (ADR 0044)."""
    if hasattr(extension, "wrap_tools") or hasattr(extension, "wrap_model"):
        return _PureHooks(extension)
    return extension


def _file_blocks(file: AgentFile) -> dict[str, Any]:
    return {
        "data": file.data,
        "compaction": file.compaction,
        "outputs": file.outputs,
        "sandbox": file.sandbox,
        "workspace": file.workspace,
        "memory": file.memory,
        "guardrails": file.guardrails,
    }


def _markdown_brain(
    file: AgentFile,
    pool: Mapping[str, FunctionTool],
    described: Mapping[str, str | None],
    configs: Mapping[str, Any],
) -> Brain:
    """The brain an agent file names, with its tools, its blocks' tools and its
    delegate tools."""
    specs: list[ToolSpec] = []
    for ref in file.tools:
        spec = resolve(ref) if ":" in ref else pool.get(ref)
        if not isinstance(spec, FunctionTool):
            raise ValueError(
                f"{file.path}: tool {ref!r} is not a @tool given to the Harness"
            )
        specs.append(spec)
    if (data := configs.get("data")) is not None:
        specs.append(SQL)
        if data.metrics is not None:
            specs.append(SEARCH_METRICS)
    if outputs := configs.get("outputs"):
        specs.append(READ_OUTPUT)
    if sandbox := configs.get("sandbox"):
        specs.append(run_command_spec(network=sandbox.network))
    if configs.get("workspace"):
        from ports.harness import file_tool_specs

        specs.extend(workspace_specs(file_tool_specs()))
    if memory := configs.get("memory"):
        specs.extend(MEMORY_TOOLS)
    for target in file.delegates:
        if target not in described:
            raise DelegationError(
                f"{file.name!r} delegates to {target!r}, which is not registered"
            )
        text = described[target]
        if not text:
            raise ValueError(f"Delegate {target!r} needs a description for its tool")
        specs.append(delegate_spec(delegate_tool(target), text))
    named: Any = resolve(file.brain) if file.brain else ToolLoopBrain
    prebuilt = _is_brain(named)
    compaction = configs.get("compaction")
    if prebuilt:  # a prebuilt instance carries its own tools and settings
        carried = [
            k
            for k in (
                "tools",
                "delegates",
                "skills",
                "model",
                "max_tokens",
                "mcp",
                "ask_user",
            )
            if getattr(file, k)
        ]
        if carried:
            raise ValueError(
                f"{file.path}: {file.brain} is a Brain instance; it has its own {carried}"
            )
        if file.citations and not (
            isinstance(named, ToolLoopBrain) and named.citations
        ):
            raise ValueError(
                f"{file.path}: citations: strict needs a brain with citations enabled"
            )
        if data is not None and SQL not in named.tools:
            raise ValueError(
                f"{file.path}: data needs the sql tool (features.data.SQL)"
            )
        if SEARCH_METRICS in specs and SEARCH_METRICS not in named.tools:
            raise ValueError(f"{file.path}: data needs the search_metrics tool")
        if outputs and READ_OUTPUT not in named.tools:
            raise ValueError(
                f"{file.path}: outputs needs the read_output tool, which"
                f" {file.brain} doesn't list (features.outputs.READ_OUTPUT)"
            )
        summaries = compaction and (
            compaction.threshold_tokens or compaction.compact_tool
        )
        if summaries and getattr(named, "compaction", None) != compaction:
            raise ValueError(
                f"{file.path}: compaction summaries are the brain's own, and"
                f" {file.brain} was built without these settings"
            )
        if memory and not all(t in named.tools for t in MEMORY_TOOLS):
            raise ValueError(
                f"{file.path}: memory needs the remember and recall tools, which"
                f" {file.brain} doesn't list (features.memory.MEMORY_TOOLS)"
            )
        brain = named
    else:  # a class or factory taking ToolLoopBrain's keywords
        answers: dict[str, Any] = {  # A3 keys go only to a brain that's given them
            key: value
            for key, value in (
                ("output", resolve(file.output) if file.output else None),
                ("answer_retries", file.answer_retries),
                ("text_nudges", file.text_nudges),
            )
            if value is not None
        }
        for key in ("mcp", "ask_user", "citations", "compaction"):
            value = compaction if key == "compaction" else getattr(file, key)
            if value:
                answers[key] = True if key == "citations" else value
        brain = named(
            name=file.name,
            prompt=file.prompt,
            tools=specs,
            skills=file.skills,
            delegates={delegate_tool(t): t for t in file.delegates},
            settings={
                k: v
                for k, v in (("model", file.model), ("max_tokens", file.max_tokens))
                if v is not None
            },
            description=file.description,
            **answers,
        )
    if brain.name != file.name:
        raise ValueError(f"{file.path}: its brain is named {brain.name!r}")
    if isinstance(brain, ToolLoopBrain) and not prebuilt:
        brain.prompt_hash = file.prompts.hash  # the file is its prompt (A2, K9)
    return brain


def _workspace(file: AgentFile) -> tuple[Path, int]:
    """The resolved workspace folder and the maximum size of its initial copy."""
    config = file.workspace
    assert config
    if isinstance(config, str):
        return (file.path.parent / config).resolve(), DEFAULT_SNAPSHOT_MAX_BYTES
    return (file.path.parent / config.folder).resolve(), config.max_bytes


def _one_sandbox(file: AgentFile) -> str | None:
    """What must match among agents that share a run's sandbox: all but `ttl_s`."""
    if file.sandbox is None:
        return None
    return file.sandbox.model_dump_json(exclude={"ttl_s"})


def _check_one_sandbox(loaded: Sequence[Any]) -> None:
    """A run has one sandbox, so agent files that can run in one run (through
    delegation) must agree on its backend, image and network (F7)."""
    files = {f.name: f for f in loaded if isinstance(f, AgentFile)}
    for root in files.values():
        reach, todo = {root.name}, list(root.delegates)
        while todo:
            name = todo.pop()
            if name in files and name not in reach:
                reach.add(name)
                todo.extend(files[name].delegates)
        settings = {_one_sandbox(files[n]) for n in reach} - {None}
        if len(settings) > 1:
            raise ValueError(
                f"{root.name!r} and its delegates share one sandbox per run, but"
                f" their sandbox: settings differ: {sorted(reach)}"
            )
        workspaces = {_workspace(files[n]) for n in reach if files[n].workspace}
        if (
            len({folder for folder, _ in workspaces}) > 1
        ):  # one copy at /workspace in the run's sandbox (F2)
            raise ValueError(
                f"{root.name!r} and its delegates share one sandbox per run, but"
                f" name different workspace: folders: {sorted(reach)}"
            )
        if len(workspaces) > 1:
            raise ValueError(
                f"{root.name!r} and its delegates share one sandbox per run, but"
                f" have different workspace: snapshot limits: {sorted(reach)}"
            )


def _check_bindings(brain: Brain, port: FunctionTools, provides: set[str]) -> None:
    """Every tool the brain lists runs a function whose spec matches its own.

    A plain ToolSpec may stand for a FunctionTool of its name when the two differ
    at most in description; delegate tools, `read_skill`, `read_output`,
    `run_command`, the workspace's tools, `remember` and `recall` run no function.
    """
    names = [spec.name for spec in brain.tools]
    twice = {n for n in names if names.count(n) > 1} | (
        brain.delegates.keys() & port.tools.keys()
    )
    if twice:
        raise ValueError(f"{brain.name!r}: tool names used twice: {sorted(twice)}")
    for spec in brain.tools:
        if spec.name in brain.delegates or (brain.skills and spec == READ_SKILL):
            continue
        if (
            (spec in (SQL, SEARCH_METRICS) and "data" in provides)
            or (spec == READ_OUTPUT and "outputs" in provides)
            or (spec.name == RUN_COMMAND and "sandbox" in provides)
            or (spec.name in WORKSPACE_TOOLS and "workspace" in provides)
            or (spec.name in MEMORY_TOOL_NAMES and "memory" in provides)
        ):
            continue
        function = port.tools.get(spec.name)
        if function is None or _binding(function) != _binding(spec):
            raise FailClosed(
                f"{brain.name!r}: tool {spec.name!r} has no @tool function with its spec"
            )


def _binding(spec: Any) -> dict[str, Any]:
    return spec.model_dump(exclude={"description"})


def _is_brain(obj: object) -> bool:
    """An instance with the Brain methods (a class has them too, unbound)."""
    return not isinstance(obj, type) and all(
        callable(getattr(obj, m, None)) for m in ("start", "decide", "fold")
    )


def _name(item: AgentSource | AgentFile) -> str:
    if isinstance(item, (Path, str)):
        return Path(item).stem
    return item.brain.name if isinstance(item, Agent) else item.name


def _description(item: Brain | Agent | AgentFile) -> str | None:
    if isinstance(item, AgentFile):
        return item.description
    return getattr(item.brain if isinstance(item, Agent) else item, "description", None)


def _qualname(obj: object) -> str:
    return f"{getattr(obj, '__module__', '?')}.{getattr(obj, '__qualname__', obj)}"


# The host's delete (F3): a ledgered write no brain ever lists (ADR 0142).
_FORGET = ToolSpec(
    name="forget",
    description="Delete one memory from a scope (host only; never a model tool).",
    input_schema={
        "type": "object",
        "properties": {"key": {"type": "string"}},
        "required": ["key"],
        "additionalProperties": False,
    },
    risk="write",
    idempotent=True,
)


class _Forget(ToolPort):
    def __init__(self, provider: MemoryProvider, scope: str):
        self.provider, self.scope = provider, scope

    async def run(self, call: ToolCall, ctx: ToolContext) -> JsonValue:
        key = str(call.args["key"])
        await self.provider.forget(self.scope, key, idempotency_key=ctx.idempotency_key)
        return key
