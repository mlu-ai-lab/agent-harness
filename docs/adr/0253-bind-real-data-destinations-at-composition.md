# 0253 · Bind real-data destinations at composition

Status: accepted for R1.1 (#462).

The deployment declares every fixed network origin used by its injected ports. Real-data mode checks the declarations before the harness opens its stores. Adapters that select destinations dynamically check the actual origin before each call and must check redirects before following them. An origin consists of the scheme, host and optional port, and approval is specific to the destination kind. Paths, credentials and query strings stay in the transport configuration. SQLite and the file audit sink are local. Postgres needs an explicit single TCP host and port for this mode.

A deployment is responsible for the code it loads and the accuracy of its declarations. Real-data mode refuses the default remote model selector, trace exporter, sandbox and MCP adapter until there is a deployment binding that checks those destinations. Network egress rules can enforce the same boundaries on processes outside the harness.

Reason: A check before the outbound call covers exporters and store setup where an error after a run starts can arrive too late.
