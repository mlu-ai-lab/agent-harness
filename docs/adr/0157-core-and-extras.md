# 0157 · One distribution with an optional adapter stack

Status: proposed in #311, 2026-12-19.

- The bare wheel runs agent files and Python brains on PlainHost and SQLite. Reason: these pieces run together without a runtime engine or an external service.
- Core keeps Pydantic, PyYAML, JSON Schema and its reference resolver, Cyclopts, the provider-free Pydantic AI Slim base, and GenAI Prices. Reason: agent files, argument validation, CLI parsing, the pinned tool-schema contract (ADR 0034) and model-port pricing all use them.
- LangGraph, Postgres, UI, and the other adapters are extras. LangGraph on SQLite needs `langgraph`; LangGraph on Postgres also needs `postgres`. PlainHost can run without an AG-UI sink or the cache observer. Reason: the core run has no UI consumer and uses no Harness cache policy.
- The default dev group installs `all`; `mem0` keeps its separate protobuf 6 job from ADR 0142. Reason: regular verification retains the protobuf 7 stack.
- CI exercises the core wheel in a clean virtual environment from outside the checkout. Reason: source-tree imports and dev dependencies can conceal package omissions.
