"""Map verified sign-in claims for the generic GCP deployment profile."""

from collections.abc import Collection, Mapping

from server.auth import (
    Authenticator,
    Caller,
    DeploymentRole,
    OIDCConfig,
    OIDCVerifier,
    Unauthorized,
)

IAP_HEADER = "x-goog-iap-jwt-assertion"
IAP_ISSUER = "https://cloud.google.com/iap"
IAP_JWKS = "https://www.gstatic.com/iap/verify/public_key-jwk"


def profile_auth(
    oidc: OIDCConfig,
    *,
    runner_groups: Collection[str],
    admin_groups: Collection[str],
    service_identities: Collection[tuple[str, str]] = (),
    groups_claim: str = "groups",
) -> Authenticator:
    """Trust groups from the configured issuer and explicit (tenant, subject) pairs."""
    runners, admins = frozenset(runner_groups), frozenset(admin_groups)
    services = frozenset(service_identities)

    def role(
        user: str, tenant: str, claims: Mapping[str, object]
    ) -> DeploymentRole | None:
        if (tenant, user) in services:
            return "runner"
        groups = claims.get(groups_claim)
        if not isinstance(groups, list):
            return None
        verified = {group for group in groups if isinstance(group, str)}
        if verified & admins:
            return "admin"
        if verified & runners:
            return "runner"
        return None

    return Authenticator(oidc=OIDCVerifier(oidc, roles=role))


class IAPAuth:
    """The IAP policy grants one role per Cloud Run service audience."""

    def __init__(self, oidc: OIDCConfig, *, tenant: str, role: DeploymentRole):
        if not tenant or role not in ("runner", "admin"):
            raise ValueError("IAP needs a tenant and a deployment role")

        # IAP has a subject but no harness tenant claim. Use the subject as the
        # verifier's second required claim, then assign the deployment tenant.
        def verified_role(
            user: str, tenant: str, claims: Mapping[str, object]
        ) -> DeploymentRole:
            issued, expires = claims.get("iat"), claims.get("exp")
            if (
                type(issued) is not int
                or type(expires) is not int
                or not 0 < expires - issued <= 660
            ):
                raise Unauthorized("IAP assertion lifetime refused")
            return role

        self.verifier = OIDCVerifier(
            oidc.model_copy(update={"tenant_claim": "sub"}), roles=verified_role
        )
        self.tenant = tenant

    def authenticate(self, headers: Mapping[str, str]) -> Caller:
        assertion = next(
            (value for name, value in headers.items() if name.lower() == IAP_HEADER),
            None,
        )
        if not assertion:
            raise Unauthorized("IAP assertion required")
        caller = self.verifier.verify(assertion)
        return Caller(
            user_id=caller.user_id,
            tenant_id=self.tenant,
            via="oidc",
            deployment_role=caller.deployment_role,
        )
