"""U66 (M2a, #178): feedback on a run (E4, S3, ADR 0082).

A POST on the run stores a rating, labels and a comment per tenant; GET lists
them. With tracing on, the app's `scores` (`ports.langfuse.send_score` in
production, a fake Langfuse here) gets a score named "rating" and one per label
(value 1) on the run's trace. A failed send never fails the request.
"""

import pytest

from ports.otel import OpenTelemetryObserver
from tests.server import LANGGRAPH_TABLES, rows, tables
from tests.support import ScriptedModel, backends, final, response, stub_xfail

LEAD = """---
description: Answers questions
---
You answer.
"""
FILES = {"lead": LEAD}


class FakeLangfuse:
    def __init__(self, fail=False):
        self.fail, self.scores = fail, []

    def __call__(self, *, trace_id, name, value, comment=None):
        self.scores.append(
            {"trace_id": trace_id, "name": name, "value": value, "comment": comment}
        )
        if self.fail:
            raise RuntimeError("Langfuse is down")


def model():
    return ScriptedModel({("llm:0",): response("Thinking."), ("llm:1",): final("42")})


async def finished_run(api, user="alice", tenant="acme"):
    client = api.client(user, tenant)
    thread, run, _ = await api.start(client, "lead", "What is the answer?")
    await api.wait(client, thread, run, "done")
    return client, thread, run


def run_rows(database):
    """Every table but feedback's and the audit trail's, row by row."""
    skip = LANGGRAPH_TABLES | {"audit"}
    return {
        t: rows(database, t)
        for t in tables(database)
        if t not in skip and "feedback" not in t
    }


@stub_xfail("#178")
@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
async def test_U66_feedback_is_stored_per_tenant_and_listed(api_client):
    api = await api_client(FILES, model())
    client, thread, run = await finished_run(api)
    url = f"/threads/{thread}/runs/{run}/feedback"
    before = run_rows(api.database)

    given = await client.post(
        url, json={"rating": 4, "labels": ["accurate", "slow"], "comment": "good"}
    )
    assert given.status_code == 200, given.text
    [listed] = (await client.get(url)).json()
    assert (listed["rating"], listed["labels"], listed["comment"]) == (
        4,
        ["accurate", "slow"],
        "good",
    )
    assert listed["user_id"] == "alice"

    bob = api.client("bob", "globex")
    assert (await bob.post(url, json={"rating": 1})).status_code == 404
    assert (await bob.get(url)).status_code == 404
    assert len((await client.get(url)).json()) == 1

    # A second rating by another user of the same tenant is kept beside the first.
    carol = api.client("carol", "acme")
    assert (await carol.post(url, json={"rating": 2})).status_code == 200
    assert [f["user_id"] for f in (await client.get(url)).json()] == ["alice", "carol"]

    assert run_rows(api.database) == before, "feedback changes nothing in the run"


@stub_xfail("#178")
async def test_U66_feedback_reaches_langfuse_as_scores_on_the_runs_trace(
    api_client, span_exporter
):
    langfuse = FakeLangfuse()
    api = await api_client(
        FILES,
        model(),
        scores=langfuse,
        observers=[OpenTelemetryObserver(span_exporter.provider)],
    )
    client, thread, run = await finished_run(api)
    [trace_id] = {span["trace_id"] for span in span_exporter.spans()}
    given = await client.post(
        f"/threads/{thread}/runs/{run}/feedback",
        json={"rating": 4, "labels": ["accurate"], "comment": "good"},
    )
    assert given.status_code == 200
    assert {(s["trace_id"], s["name"], s["value"]) for s in langfuse.scores} == {
        (trace_id, "rating", 4),
        (trace_id, "accurate", 1),
    }
    [rating] = [s for s in langfuse.scores if s["name"] == "rating"]
    assert rating["comment"] == "good"


@stub_xfail("#178")
async def test_U66_a_failing_langfuse_never_fails_the_request(
    api_client, span_exporter
):
    langfuse = FakeLangfuse(fail=True)
    api = await api_client(
        FILES,
        model(),
        scores=langfuse,
        observers=[OpenTelemetryObserver(span_exporter.provider)],
    )
    client, thread, run = await finished_run(api)
    url = f"/threads/{thread}/runs/{run}/feedback"
    given = await client.post(url, json={"rating": 1, "labels": ["wrong"]})
    assert given.status_code == 200
    assert langfuse.scores, "the send was tried"
    [listed] = (await client.get(url)).json()
    assert listed["rating"] == 1


@stub_xfail("#178")
async def test_U66_without_tracing_feedback_is_only_stored(api_client):
    api = await api_client(FILES, model())  # no scores: tracing is off
    client, thread, run = await finished_run(api)
    url = f"/threads/{thread}/runs/{run}/feedback"
    assert (await client.post(url, json={"rating": 5})).status_code == 200
    assert [f["rating"] for f in (await client.get(url)).json()] == [5]
    missing = await client.post(
        f"/threads/{thread}/runs/no-such-run/feedback", json={"rating": 5}
    )
    assert missing.status_code == 404
