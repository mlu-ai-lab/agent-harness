# 0257 · Scope real-data run access to thread users

Status: accepted for R1.3 (#464).

Real-data HTTP uses the authenticated deployment role and the existing thread
owner. Runners and automation can use their own threads. Admins can read all
threads in their tenant. Starting a run and changing run state still require
ownership, preserving the boundary between one user's results and another's.
Automation signs in as a configured service identity with runner access.
Real-data HTTP requires deployment roles, and shared-key HTTP authentication and
signed webhooks are unavailable in this mode.

Admins can read and replace the serving composition's destination allowlist
through the settings API. The replacement must still cover active fixed
destinations. Dynamic adapters use the serving harness's policy at dispatch.
The profile's customisation dials supply the allowlist at startup.

Reason: Thread ownership and tenant isolation keep results private while letting deployment admins manage policy and inspect their tenant's runs.
