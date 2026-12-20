# 0238 · Prove the Tailscale Serve hop

Status: proposed in #437.

In the Mac mini profile, configure Tailscale Serve to prepend a private random
path segment to the loopback web target. The web listener checks the socket
peer and that segment, removes the prefix before routing, and replaces any
incoming marker header with the configured marker. The harness checks the
marker again on loopback and maps the Serve login using deployment
configuration. The harness listener uses the socket peer with forwarded-header
rewriting disabled. The marker stays in server-side deployment configuration.

Reason: Serve replaces the identity headers but does not set a custom marker,
and a direct request to a loopback listener can supply arbitrary headers.

Tickets: [#437](https://github.com/mlu-ai-lab/agent-harness/issues/437), [#438](https://github.com/mlu-ai-lab/agent-harness/issues/438).
