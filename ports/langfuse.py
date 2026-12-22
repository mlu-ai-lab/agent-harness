"""Feedback scores in Langfuse (E4, #178, ADR 0082, ADR 0144): the one module that
imports langfuse.

A rating reaches the run's trace as a score named "rating", and each label as a
score named after it with value 1. The `langfuse` SDK is an optional extra
(`langfuse`, pinned in pyproject.toml); the server calls `send_score` only when
tracing is on, and a failed send is logged by the caller and never fails its
request.

Only the SDK's generated REST client is used (`LangfuseAPI`, `scores.create`):
one synchronous POST of one score, so a refusal raises here, where the caller
logs it. The SDK's `Langfuse` client would queue the score for a background
thread and start its own OpenTelemetry tracer provider, which traces don't use
(they go over OTLP, ADR 0090).

The keys and the host come from the environment, under the SDK's own names:
`LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` (through Doppler, never a file) and
`LANGFUSE_BASE_URL` (Langfuse Cloud when unset).
"""

import os
from collections.abc import Callable
from functools import cache
from importlib.metadata import version

from contract.erasure import ErasureUnavailable, PendingErasure, erasure_key
from contract.erasure_rows import ErasureRows
from contract.extras import extra_imports
from contract.real_data import origin

CLOUD = "https://cloud.langfuse.com"
TIMEOUT_S = 10


def send_score(
    *, trace_id: str, name: str, value: float, comment: str | None = None
) -> None:
    """One score on the trace `trace_id` (32 hex digits, the run's OpenTelemetry trace)."""
    with extra_imports("langfuse"):
        from langfuse.api import CreateScoreRequest
        from langfuse.api.scores.types.create_score_batch_results import (
            CreateScoreBatchResults,
        )

    public, secret = _key("LANGFUSE_PUBLIC_KEY"), _key("LANGFUSE_SECRET_KEY")
    base = os.environ.get("LANGFUSE_BASE_URL") or CLOUD
    score = CreateScoreRequest(
        trace_id=trace_id,
        name=name,
        value=value,
        comment=comment,
        data_type="NUMERIC",
    )
    answer = _client(base, public, secret).scores.create(
        request=[score], request_options={"max_retries": 0}
    )
    if isinstance(answer, CreateScoreBatchResults) and answer.rejected:
        raise RuntimeError(f"Langfuse rejected the score {name!r}: {answer.errors}")


def _key(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"{name} is not set: no score sent")
    return value


@cache
def _client(base: str, public: str, secret: str):
    """One REST client per host and key pair, reused across scores."""
    from langfuse.api import LangfuseAPI

    return LangfuseAPI(
        base_url=base,
        username=public,
        password=secret,
        x_langfuse_public_key=public,
        x_langfuse_sdk_name="python",
        x_langfuse_sdk_version=version("langfuse"),
        timeout=TIMEOUT_S,
        follow_redirects=False,
    )


class LangfuseTraceErasure:
    """Delete metadata-only traces for this deployment's tenant and project."""

    def __init__(self, tenant: str, rows: Callable[[], ErasureRows], client: Callable):
        self.tenant, self.rows, self.client = tenant, rows, client

    @classmethod
    def configured(
        cls,
        tenant: str,
        rows: Callable[[], ErasureRows],
        *,
        endpoint: str,
        public_key: str,
        secret_key: str,
    ) -> LangfuseTraceErasure:
        endpoint = origin(endpoint)
        if not endpoint.startswith("https://") or not public_key or not secret_key:
            raise ValueError("Set a private HTTPS Langfuse origin and project keys")

        def client():
            with extra_imports("langfuse"):
                return _client(endpoint, public_key, secret_key)

        return cls(tenant, rows, client)

    def erase_by_code(self, tenant_id: str, code: str) -> PendingErasure:
        self._submit(tenant_id, code)
        return PendingErasure()

    def recheck_by_code(self, tenant_id: str, code: str) -> int | PendingErasure:
        rows, operation, client = self._submit(tenant_id, code)
        refs = rows.trace_refs(tenant_id, operation)
        if any(self._present(client, trace_id) for trace_id in refs):
            return PendingErasure()
        return sum(refs.values())

    def _submit(self, tenant: str, code: str):
        if tenant != self.tenant:
            raise ErasureUnavailable("The trace project does not serve this tenant")
        rows, operation, client = self.rows(), erasure_key(tenant, code), self.client()
        try:
            for trace_id, seen in rows.trace_refs(tenant, operation).items():
                if self._present(client, trace_id):
                    if not seen:
                        # Persist before submitting: absence on restart would hide this count.
                        rows.remember_trace(tenant, operation, trace_id, seen=True)
                    client.trace.delete(trace_id, request_options={"max_retries": 0})
        except Exception:
            raise ErasureUnavailable(
                "The trace backend could not accept erasure"
            ) from None
        return rows, operation, client

    @staticmethod
    def _present(client, trace_id: str) -> bool:
        cursor = None
        while True:
            page = client.observations.get_many(
                trace_id=trace_id,
                fields="core",
                limit=1,
                cursor=cursor,
                request_options={"max_retries": 0},
            )
            if page.data:
                return True
            if page.meta.cursor is None:
                return False
            if page.meta.cursor == cursor:
                raise ErasureUnavailable("The trace backend returned a repeated cursor")
            cursor = page.meta.cursor
