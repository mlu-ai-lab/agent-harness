"""Map verified sign-in claims for the generic GCP deployment profile."""

from collections.abc import Collection, Mapping

from server.auth import Authenticator, DeploymentRole, OIDCConfig, OIDCVerifier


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
