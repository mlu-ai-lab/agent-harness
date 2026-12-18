**Extension**:
A unit of the tool and model pipeline an agent is built with. It may wrap a port (a port wrapper, which does I/O), add a pure hook (`model_view`, `check`), and declare the capabilities it provides, such as `"ledger"` or `"approvals"`.
_Avoid_: plugin, middleware, hook (a hook is one kind of member)
