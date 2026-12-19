# How is Agent Harness organised?

## Which layer owns which decisions?

| Layer | Responsibility |
| --- | --- |
| [Kernel](../../kernel/) | Execution rules shared by all agents, including effects, budgets and tool policy ordering. |
| [Contract](../../contract/) | Implementations of guarantees and shared data contracts, such as the ledger and transcript. |
| [Features](../../features/) | Optional agent capabilities, such as skills and memory. |
| [Ports adapters](../../ports/) | Integration code for providers, storage, telemetry and other external dependencies. |
| [Runtimes](../../runtimes/) | In-process execution and durable execution behind the host interface. |
| [Agent layer](../../agents/) | Agent files, brains, tools and assembly through `Harness`. |
| [Server](../../server/) | HTTP API and operational entry points for threads and runs. |

A port is an interface the harness owns. The repository's ports directory holds adapters that implement those interfaces. See the [architecture diagram](../architecture.html) and [PRD §5](../../prd.md#5-architecture).

The effect-level `Observer` and `EffectContext` still come from `kernel.observer`. For run and human callbacks, import the richer `Observer` and `RunInfo` from `contract.observer`. Import version stamps and compatibility policy from `contract.version`, UI event projection from `contract.events`, model accounting from `contract.charges` and spend windows from `contract.spend`. [Kernel observer](../../kernel/observer.py) · [Contract observer](../../contract/observer.py) · [ADR 0165](../adr/0165-verify-kernel-moveout.md)

## Which imports are allowed?

The six packages in the layer contract may import downward. Features and adapters are siblings and must stay independent. That lets the assembly layer select a feature and its backing adapter without either package knowing about the other. [ADR 0065](../adr/0065-ideas-from-pi.md)

The layer contract is in [pyproject.toml](../../pyproject.toml). One shared contract is the transcript. [Msg](../../contract/messages.py "symbol:Msg") records typed message parts so provider adapters can translate them at the boundary.

```python
class Msg(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    parts: list[Part]
    provider_raw: JsonValue = None  # raw provider blocks, kept losslessly
```

[View on GitHub](../../contract/messages.py "symbol:Msg")

## Which runtime should I read first?

Read `PlainHost` for the in-process path and `LangGraphHost` for the checkpointed path used by pause and resume. They share the execution rules. The durable host adds saved steps and one live execution per thread. [Plain host](../../runtimes/plain.py "symbol:PlainHost") · [Durable host](../../runtimes/langgraph.py "symbol:LangGraphHost") · [ADR 0012](../adr/0012-langgraph-host.md)
