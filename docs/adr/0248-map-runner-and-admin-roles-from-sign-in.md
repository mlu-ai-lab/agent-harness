# 0248 · Map runner and admin roles from sign-in

Status: proposed for Mi’s review (R1, 20 December 2026).

Map runner and admin roles from the deployment profile's authenticated identity claims. Use group membership on GCP and configured identities on the Mac mini. Runners can start runs and see their own results. Admins can see all runs, erase and change settings. Automation uses the deployment's service identity.

Reason: The same access rules apply across sign-in providers and automation can use a service identity without a shared key.

Tickets: [#460](https://github.com/mlu-ai-lab/agent-harness/issues/460), [#464](https://github.com/mlu-ai-lab/agent-harness/issues/464).
