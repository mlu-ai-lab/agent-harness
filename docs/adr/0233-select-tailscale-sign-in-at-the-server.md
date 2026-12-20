# 0233 · Select Tailscale sign-in at the server

Status: proposed for Mi’s review (F2, 20 December 2026).

Select the Tailscale sign-in add-on through the existing sign-in setting. Trust identity headers only for requests from Tailscale Serve on the same machine, checking both loopback and the Serve marker, and refuse the headers from other sources. Map the Tailscale login to a harness user and tenant. The shell opens the web app without a sign-in screen on that deployment. Google remains selectable and the default for public hosting.

Reason: The owner's private deployment already has an identity at its trusted ingress.

Tickets: [#435](https://github.com/mlu-ai-lab/agent-harness/issues/435), [#437](https://github.com/mlu-ai-lab/agent-harness/issues/437).
