**Durable step**:
Work whose result the runtime saves before the run goes on. On resume or replay the saved result is reused, not redone. Every model call, tool call, sub-agent, question and pin is one, and all I/O happens inside one.
_Avoid_: task (LangGraph's word for how a step is built), node, activity
