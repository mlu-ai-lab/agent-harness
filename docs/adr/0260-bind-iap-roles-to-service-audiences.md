# 0260 · Bind IAP roles to separate Cloud Run service audiences

Status: accepted for R1.5 (#466), implementing ADR 0248 and ADR 0252.

Run the same application image and database behind two IAP-protected Cloud Run
services. Bind the runner group and configured automation service accounts to
the runner service. Bind the admin group to the admin service. Verify the IAP
assertion's signature, issuer, expiry and service audience before mapping its
subject to the service's role and the deployment's tenant. The runner service
hosts the versioned worker. The admin service uses the same queue and stores.

Reason: IAP checks group membership at ingress and signs service audiences, so
the application can enforce both roles without a separate directory credential.
