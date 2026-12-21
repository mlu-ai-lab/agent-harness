from contract.audit import AuditEvent
from deployments.gcp.audit import CloudLoggingAudit


def test_cloud_audit_writes_structured_events_without_a_payload_envelope():
    entries = []
    CloudLoggingAudit(entries.append).emit(AuditEvent("settings_changed"))
    assert entries == [
        {
            "kind": "settings_changed",
            "reader_code": None,
            "destination": None,
            "tool": None,
            "source": None,
            "run_id": None,
        }
    ]


def test_iap_assigns_the_role_and_tenant_of_the_verified_service(fake_oidc):
    from deployments.gcp.auth import IAP_HEADER, IAPAuth

    auth = IAPAuth(fake_oidc.config, tenant="configured", role="runner")
    token = fake_oidc.headers(
        "synthetic-user", "untrusted", claims={"role": "tenant_admin"}
    )["Authorization"].removeprefix("Bearer ")
    caller = auth.authenticate({IAP_HEADER: token})
    assert caller.user_id == "synthetic-user"
    assert caller.tenant_id == "configured"
    assert caller.deployment_role == "runner"
    assert caller.role is None


def test_iap_rejects_a_token_for_the_runner_service_at_the_admin_service(fake_oidc):
    import pytest

    from deployments.gcp.auth import IAP_HEADER, IAPAuth
    from server.auth import Unauthorized

    config = fake_oidc.config.model_copy(update={"audience": "admin-service"})
    auth = IAPAuth(config, tenant="configured", role="admin")
    headers = fake_oidc.headers("synthetic-user", "untrusted")
    with pytest.raises(Unauthorized, match="IAP assertion required"):
        auth.authenticate(headers)
    with pytest.raises(Unauthorized, match="token refused"):
        auth.authenticate(
            {IAP_HEADER: headers["Authorization"].removeprefix("Bearer ")}
        )


def test_langfuse_acceptance_and_query_absence_do_not_prove_erasure(tmp_path):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    from tests.r1_deployment import LangfuseService
    from tests.r1_masking import TENANT

    service = LangfuseService(tmp_path / "traces.json")
    code = "synthetic-code"
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(service))
    tracer = provider.get_tracer("fixture")
    try:
        tracer.start_span("original", attributes={"reader": code}).end()
        service.advance_ingestion()
        tracer.start_span("already-accepted", attributes={"reader": code}).end()
        service.accept_erasure(TENANT, code)
        assert service.matching(code)
        service.advance_deletion()
        assert not service.matching(code)
        service.advance_ingestion()
        assert len(service.matching(code)) == 1
        assert service.erase_by_code(TENANT, code) == 2
    finally:
        provider.shutdown()


async def test_vertex_binding_refuses_an_agent_model_override(monkeypatch):
    import google.auth
    import pytest
    from google.auth.credentials import AnonymousCredentials

    from kernel.effects import ModelFailure
    from kernel.ports import ModelRequest
    from ports.model import vertex_model

    monkeypatch.setenv("HARNESS_REAL_DATA", "true")
    monkeypatch.setattr(
        google.auth,
        "default",
        lambda **kwargs: (AnonymousCredentials(), "synthetic-test"),
    )

    async with vertex_model(
        project="synthetic-test", region="us-central1", model="gemini-fixture"
    ) as model:
        request = ModelRequest(
            path=("llm:0",), messages=[], settings={"model": "openai:unlisted"}
        )
        with pytest.raises(ModelFailure, match="fixed Vertex model"):
            await model.complete(request)


def test_iap_rejects_an_excessively_long_assertion(fake_oidc):
    import pytest

    from deployments.gcp.auth import IAP_HEADER, IAPAuth
    from server.auth import Unauthorized

    auth = IAPAuth(fake_oidc.config, tenant="configured", role="runner")
    token = fake_oidc.token("synthetic-user", "fixture", expires_in=3600)
    with pytest.raises(Unauthorized, match="lifetime"):
        auth.authenticate({IAP_HEADER: token})
