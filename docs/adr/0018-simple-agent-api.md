# 0018 · Simple agent API: markdown agents, `@tool` and `Harness`, as sugar over the explicit API

Status: proposed for Mi's review in #33, 2026-12-09

Goal: defining and running an agent is as short as in Pi, while the owner keeps the loop. The kernel doesn't change. The layer builds everything with `make_agent`, `build_registry` and `PlainHost` or `LangGraphHost`, and all of it stays public. The design came from an arena (Claude Opus and GPT-6.2-Sol, judged by Gemini 4 Neon): candidate 1 is the base, with grafts from candidate 2.

## Decisions

- The layer lives in `agents/`: `agents/tools.py` (`@tool`, `FunctionTool`, `FunctionTools`), `agents/agentfile.py` (`AgentFile`, `load_agent_file`, `resolve`) and `agents/harness.py` (`Harness`). Reason: `agents/` is in G1/G2's `PRODUCTION` list. A new top-level package would escape those checks unless someone edited a protected test.
- `@tool` returns a `FunctionTool`, a `ToolSpec` subclass that also holds the function. The schema comes from the type hints (pydantic `create_model`, `extra="forbid"`), and the description from the docstring. The flags are `risk`, `approval` (sets `requires_approval`), `idempotent`, `timeout_s` and `max_attempts`. A parameter annotated `ToolContext` gets the call's context and stays out of the schema. Reason: a brain lists the tool like any spec and the kernel sees only a spec, so a spec and its function can't drift apart.
- `@tool` rejects the names `final_answer` and `read_skill`. Reason: brains answer those calls themselves, so a function under either name would never run.
- `FunctionTools` is the host's one ToolPort. It is built from the `tools=` list and every `FunctionTool` a registered brain lists, and it runs each call by tool name. A second function under one name raises. Arguments that fail the function's pydantic model raise `ToolFailure("invalid_args", nothing_sent=True)`. Reason: the kernel's per-agent allowlist (invariant 11) already keeps each agent to its own tools, so one shared table is safe.
- A brain may list a plain `ToolSpec` when a `FunctionTool` of that name is in the port and the two specs match apart from the description. Any other spec without a matching function raises `FailClosed` at build time, for every agent. Delegate tools and `read_skill` are exempt. Reason: a tool the host can't run should fail before a run starts, and a mismatched risk or approval flag must never reach the function.
- An agent file is `<dir>/<name>.md`, YAML frontmatter and then the prompt. The keys are `name` (optional, must match the file name), `description` (required), `model`, `tools`, `delegates`, `skills`, `max_steps` (default 50) and `brain`. `Frontmatter` is a pydantic model with `extra="forbid"`, so an unknown key raises, and so does a key the layer derives (`prompt`, `path`, `prompts`). A symlinked agent file raises. Reason: parse at the boundary, so a misspelt key fails at load instead of being ignored.
- `features/skills.split_frontmatter(text, document=...)` parses agent files and `SKILL.md` alike. It raises `ValueError` naming the document. `SKILL.md` keeps raising `SkillError`. Reason: invariant 1 allows one yaml module, and a frontmatter error in an agent file isn't a skill error.
- `tools:` entries name `@tool`s passed as `tools=`, or `module:attr` for a `FunctionTool` defined elsewhere. Reason: the file stays data, and the functions stay code.
- `delegates: [x]` becomes a delegate tool `ask_x`, described by `x`'s description: its file's `description`, or `description` on a Python brain. A missing description raises `ValueError`. An unknown target raises `DelegationError` with the kernel's wording. Reason: the parent's model picks a delegate by its description, and `explain()` shows the generated name and text.
- `brain: module:attr` names the agent's brain. A class or factory is called with ToolLoopBrain's keywords (`name, prompt, tools, skills, delegates, settings, description`). A Brain instance is used as it is, and then the file may not set `tools`, `delegates`, `skills` or `model`, which the instance carries. Either way the brain's `name` must match the file. The default is `ToolLoopBrain`. Reason: a ToolLoopBrain subclass with ADR 0017 overrides fits with no glue, and a prebuilt brain shouldn't silently ignore what its file lists.
- `model:` is sent as `CallLLM.settings["model"]` through ToolLoopBrain's new `settings=` keyword, which also gained `description=`. In M0 the scripted model ignores it. In M1, P1 routes on it. Without `model:`, settings stay `{}`. Reason: the field shows up in `ModelRequest.settings` and the run record today, without a second model registry, and agents without it behave as before.
- For each agent the layer builds (a markdown file or a bare Brain), it adds `LedgerExtension` when a tool isn't `read`, `ApprovalsExtension` when a tool needs approval, `SkillsExtension` when the agent has skills, and `PermissionsExtension(brain.tools)` always. It skips any capability the owner's own extensions for that agent provide (`Harness(extensions={"name": [...]})`). Reason: invariant 9 holds by default, and the allowlist shows up as an extension in `explain()`.
- An agent with skills needs `skills=[SkillSource(...)]`, and the host then gets a `Pinner`. Without sources the layer raises `ValueError`. Reason: the layer never invents a skill source or a trust level (C3, F1).
- An explicit `Agent` from `make_agent` is taken as it is: nothing is added, and `extensions=` for it raises. Reason: it is the escape hatch, so every kernel check (`FailClosed`, `DelegationError`) still fires for it.
- `Harness.from_dir(folder, agents=[...])` loads every `*.md` in the folder, then `agents`, and an entry in `agents` replaces the file of the same name. The `Harness([...])` list itself has no precedence rule: one name twice raises `DelegationError`. Reason: an owner swaps a markdown agent for a Python brain without copying files, and `explain()` shows the source that won.
- `run(agent, task, *, thread=None)` uses a fresh uuid thread when none is given. `resume(run, answers)` takes the `Paused` status (its requests carry the thread) or a thread id. `Harness.approve(request, approver)` builds the `Decision` bound to the request's `args_hash`. Every store and checkpoint shares `<home>/harness.sqlite` (default `.harness/`, git-ignored), so a new `Harness` on the same home resumes in a new process. Reason: a fixed default thread would collide with a paused run on LangGraph, and a pause shouldn't strand a run whose thread the caller never chose.
- `Harness` imports the runtime it uses inside its constructor. Reason: it is a composition root, and a plain-only user shouldn't import LangGraph.
- Code-only settings (extensions, `PermissionsExtension` limits, stores) attach by agent name, never in frontmatter. Reason: extensions hold stores and I/O config, which is code.
- `final_answer` handling and the accept/discard join stay private, as in ADR 0017. Reason: they are A1's semantics.

## Public API

```python
# agents/tools.py
def tool(fn=None, /, *, name=None, description=None, risk="read", approval=False,
         idempotent=False, timeout_s=None, max_attempts=1) -> FunctionTool
class FunctionTool(ToolSpec):              # .fn, callable, async .invoke(call, ctx)
class FunctionTools(ToolPort):             # FunctionTools(tools); .tools: dict[str, FunctionTool]

# agents/agentfile.py
class Frontmatter(BaseModel)               # name, description, model, tools, delegates, skills, max_steps, brain
class AgentFile(Frontmatter)               # + prompt, path, prompts: Prompts (A2 hash)
def load_agent_file(path: Path) -> AgentFile
def resolve(ref: str) -> Any               # "module:attr"

# agents/harness.py
type AgentSource = Path | str | Brain | Agent
class Harness:
    def __init__(self, agents: Sequence[AgentSource], *, model: ModelPort,
                 tools: Sequence[FunctionTool] = (), runtime: Literal["plain", "langgraph"] = "plain",
                 home: Path | str = Path(".harness"),
                 extensions: Mapping[str, Sequence[Extension]] | None = None,
                 skills: Sequence[SkillSource] = (), human: HumanPort | None = None,
                 observers: Sequence[Observer] = (), run_step_budget: int = 500)
    @classmethod
    def from_dir(cls, folder: Path | str, *, agents: Sequence[AgentSource] = (), **options) -> Harness
    registry: Registry; tool_port: FunctionTools; host: Host; outbox: Outbox; database: Path
    async def run(self, agent: str, task: str, *, thread: str | None = None) -> RunStatus
    async def resume(self, run: Paused | str, answers: Mapping[str, Decision]) -> RunStatus
    @staticmethod
    def approve(request, approver, *, approved=True, message=None) -> Decision
    def explain(self) -> dict
def delegate_tool(agent: str) -> str       # "ask_<agent>"

# agents/toolloop.py: ToolLoopBrain(name, prompt, tools, *, skills=(), delegates=None,
#                                   settings=None, description="")
# features/skills.py: split_frontmatter(text, *, document="Markdown") -> (dict, body)
# agents/prompts.py:  prompts_of(raw: Mapping[str, bytes]) -> Prompts
```

## Before and after (measured with `wc -l`)

| | Files | Lines |
|---|---|---|
| Before | the hand-wired demo (`ToolSpec` JSON schema, `make_agent`, `build_registry`, a host per runtime) | 138, or 167 after `ruff format` |
| After | `examples/counter/demo.py` 118 + `agents/lead.md` 5 + `agents/counter.md` 5 | 128, ruff-formatted and passing `ty` strictly |

- The after-demo runs both counters on both runtimes (four runs, not three) and has `--explain`. Its answers and effect paths match the baseline's.
- Most lines in both demos are the scripted model, the hand-written `RuleCounter` and the printing, which the layer doesn't touch. The lines that define and wire agents (tool spec, ToolPort, agent definitions, registry, host) go from 31 to 23: `count_words` 4, two agent files 10, `Harness.from_dir(...)` 9.

## How loop control is preserved

| Owner need | How |
|---|---|
| A markdown agent picks its loop | `brain: module:attr`, a class or factory called with ToolLoopBrain's keywords, or a prebuilt Brain instance used as it is |
| Change one loop decision | Subclass ToolLoopBrain and override an ADR 0017 hook (`model_view`, `plan_call`, `render_result`, `on_text_reply`, `stop`), then name the class in `brain:` |
| Mix Python brains and markdown agents | One `Harness([...])` list takes agent files, Brains and `make_agent` Agents, as parents or children. The example has a markdown parent with a Python child. The tests have a Python ToolLoopBrain parent with a markdown child |
| See what the layer did | `explain()` lists every agent's source, brain class, tool specs (with the generated `ask_*` tools), model tools (with `final_answer`), delegates, extensions with `added_by: harness \| you`, prompt, prompt hash and model, plus the tool port's functions. `registry`, `tool_port` and `host` are public |
| Leave the layer | Pass a `make_agent` Agent (taken as is), or build a host from `harness.registry`, or skip `Harness` and use `make_agent`, `build_registry` and a host directly |
| Kernel untouched | `git diff` of `kernel/`, `tests/spec`, `tests/crash`, `tests/contract` and `tests/arch` against #32's branch is empty |

## Guarantees

- `make_agent` and `build_registry` run for every agent, so every kernel check applies. The layer only picks the extensions it passes them.
- `"ledger"` is added for any `write` or `irreversible` tool (invariants 6 and 9). It also lists side effects, which K4 needs for a delegate with such tools.
- `"approvals"` is added for any `requires_approval` tool (invariants 7 and 9). On LangGraph a run pauses, and the tool runs once, after `resume`, even from a second `Harness` on the same home. On plain, a `human=` HumanPort answers inline, and without one the host raises `FailClosed`.
- `"skills"` is added when an agent has skills, and the host gets a `Pinner` (C3, invariant 10).
- `"permissions"` is added with the brain's own tools (C4, invariant 11).
- The layer adds nothing to an explicit `Agent`, so `make_agent` still raises `FailClosed` for a write tool without a ledger, and `build_registry` still raises `DelegationError` for a delegate without side-effect listing, an unregistered target, a cycle or a name registered twice.
- Validation (`JsonSchemaValidator` is always passed), strike counting, approval binding and the ledger step are unchanged kernel and contract code. A FunctionTool runs inside the same `ToolStep` as any other tool.
- `tests/unit/test_harness.py`, `tests/unit/test_function_tools.py`, `tests/unit/test_agent_files.py` and `tests/unit/test_counter_example.py` check these. The `simple` verify journey drives the example in fresh processes on both hosts.

## Notes for Mi

- **A2.** A2 puts prompts in `agents/<agent>/prompts/`. A markdown agent is one file that can live in any folder, so the layer hashes it as its agent's prompt file with A2's algorithm (`agents/prompts.prompts_of`, factored out of `load_prompts`) over `{"<name>.md": raw bytes}`, frontmatter included. A change to `tools:` or `model:` changes the hash like a change to the prompt. prd.md A2 now says so (approved by Mi, 2026-12-10): prompt files live in `agents/<agent>/prompts/` "or one markdown agent file `<agent>.md` (frontmatter included) hashed the same way, with its file name as the path". The hash equals A2's hash of a prompts folder holding only that file (`tests/unit/test_agent_files.py`). Agents that need several prompt files or `tools/<tool>.md` overrides keep the folder and the explicit API.
- **P2.** In M1, `pydantic_ai.Tool(fn).tool_def` replaces the schema derivation inside `@tool`, in its one adapter module, behind the same signature. Agent code doesn't change, but schemas may change shape once (pydantic's `title` keys, for example). K9 records that as a tool version change, before any production run exists.
