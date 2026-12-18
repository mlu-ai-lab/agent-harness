"""#178 (E4, ADR 0144): feedback edges U66 leaves out: the store on both
backends, the run's saved trace id, thumbs ratings, refused bodies, and the
Langfuse adapter against a fake scores endpoint."""

import base64
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from langfuse.api.core.api_error import ApiError

from contract.feedback import Feedback
from ports import langfuse
from runtimes.wiring import Backend
from tests.server import service_harness
from tests.support import ScriptedModel, backends, final, response

LEAD = "---\ndescription: Answers questions\n---\nYou answer.\n"
FILES = {"lead": LEAD}


def model():
    return ScriptedModel({("llm:0",): response("Thinking."), ("llm:1",): final("42")})


def entry(run_id="r1", user_id="alice", tenant_id="acme", **fields):
    values = {"rating": 4.0, "labels": ["a"], "comment": None, "at": 1.0} | fields
    return Feedback(
        thread_id="t1", run_id=run_id, tenant_id=tenant_id, user_id=user_id, **values
    )


# ---- the store -------------------------------------------------------------------


@pytest.mark.parametrize("tmp_stores", backends(None), indirect=True)
def test_feedback_is_listed_per_run_and_tenant_oldest_first(tmp_stores):
    store = Backend(tmp_stores.database).feedback
    store.add(entry(user_id="alice", at=2.0, comment="good"))
    store.add(entry(user_id="carol", at=1.0, labels=[]))
    store.add(entry(run_id="r2"))
    store.add(entry(tenant_id="globex", user_id="bob"))

    listed = store.run("t1", "r1", tenant_id="acme")
    assert [(f.user_id, f.labels, f.comment) for f in listed] == [
        ("alice", ["a"], "good"),
        ("carol", [], None),
    ], "in the order given, whatever the clock says"
    assert [f.user_id for f in store.run("t1", "r1", tenant_id="globex")] == ["bob"]
    assert store.run("t1", "r9", tenant_id="acme") == []


# ---- the run's trace -------------------------------------------------------------


async def test_each_run_reads_back_the_trace_id_saved_with_it(tmp_path):
    scripted = ScriptedModel(
        {
            ("llm:0",): final("one"),
            ("llm:1",): final("two"),
        }
    )
    harness = service_harness(tmp_path, FILES, scripted)
    try:
        first = await harness.run("lead", "Q1", thread="t1")
        second = await harness.run("lead", "Q2", thread="t1")
        traces = {
            harness.trace_id("t1", first.run_id),
            harness.trace_id("t1", second.run_id),
        }
        assert len(traces) == 2 and all(len(t or "") == 32 for t in traces)
        assert harness.trace_id("t1", "no-such-run") is None
        assert harness.trace_id("t9", first.run_id) is None
    finally:
        harness.close()


# ---- the routes ------------------------------------------------------------------


class Scores:
    def __init__(self, failing=()):
        self.failing, self.sent = set(failing), []

    def __call__(self, *, trace_id, name, value, comment=None):
        self.sent.append((name, value))
        if name in self.failing:
            raise RuntimeError(f"{name} refused")


async def finished(api):
    client = api.client("alice", "acme")
    thread, run, _ = await api.start(client, "lead", "What is the answer?")
    await api.wait(client, thread, run, "done")
    return client, f"/threads/{thread}/runs/{run}/feedback"


async def test_thumbs_up_and_down_are_ratings_1_and_0(api_client):
    api = await api_client(FILES, model())
    client, url = await finished(api)
    for thumb in ("up", "down"):
        assert (await client.post(url, json={"rating": thumb})).status_code == 200
    assert [f["rating"] for f in (await client.get(url)).json()] == [1, 0]


@pytest.mark.parametrize(
    "body",
    [
        {"rating": "sideways"},
        {"rating": None},
        {"labels": ["a"]},
        {"rating": 1, "labels": [""]},
        {"rating": 1, "labels": "accurate"},
    ],
)
async def test_a_bad_body_is_a_422_and_stores_nothing(api_client, body):
    api = await api_client(FILES, model())
    client, url = await finished(api)
    assert (await client.post(url, json=body)).status_code == 422
    assert (await client.get(url)).json() == []


@pytest.mark.parametrize(
    ("rating", "error_type", "error_input"),
    [
        ("NaN", "finite_number", "nan"),
        ("Infinity", "finite_number", "inf"),
        ("-Infinity", "finite_number", "-inf"),
        ('[{"nested": NaN}, 1.5]', "float_type", [{"nested": "nan"}, 1.5]),
    ],
)
async def test_a_non_finite_rating_is_a_422(
    api_client, rating, error_type, error_input
):
    api = await api_client(FILES, model())
    client, url = await finished(api)
    # Send the literal body so the client's JSON encoder cannot reject it first.
    rejected = await client.post(
        url,
        content=f'{{"rating": {rating}}}',
        headers={"Content-Type": "application/json"},
    )

    assert rejected.status_code == 422
    assert any(
        error["loc"] == ["body", "rating", "float"]
        and error["type"] == error_type
        and error["input"] == error_input
        for error in rejected.json()["detail"]
    )
    assert (await client.get(url)).json() == []


async def test_a_repeated_label_is_one_score(api_client, span_exporter):
    from ports.otel import OpenTelemetryObserver

    scores = Scores()
    api = await api_client(
        FILES,
        model(),
        scores=scores,
        observers=[OpenTelemetryObserver(span_exporter.provider)],
    )
    client, url = await finished(api)
    given = await client.post(url, json={"rating": 3, "labels": ["a", "b", "a"]})
    assert given.status_code == 200
    assert given.json()["labels"] == ["a", "b"]
    assert scores.sent == [("rating", 3), ("a", 1), ("b", 1)]


async def test_one_failed_score_never_stops_the_others(api_client, caplog):
    scores = Scores(failing={"rating"})
    api = await api_client(FILES, model(), scores=scores)
    client, url = await finished(api)
    with caplog.at_level(logging.WARNING, logger="server.feedback"):
        given = await client.post(url, json={"rating": 2, "labels": ["slow"]})
    assert given.status_code == 200
    assert scores.sent == [("rating", 2), ("slow", 1)]
    assert "rating refused" in caplog.text
    assert len((await client.get(url)).json()) == 1


# ---- the Langfuse adapter --------------------------------------------------------


class FakeScoresAPI:
    """Langfuse's `POST /api/public/scores`, answering `status` with `body`."""

    def __init__(self, status=202, body=None):
        self.requests: list[dict] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers["Content-Length"])
                fake.requests.append(
                    {
                        "path": self.path,
                        "auth": self.headers.get("Authorization"),
                        "json": json.loads(self.rfile.read(length)),
                    }
                )
                payload = json.dumps(body or {"message": "Accepted"}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def scores_api(monkeypatch):
    made = []

    def make(**options):
        fake = FakeScoresAPI(**options)
        made.append(fake)
        monkeypatch.setenv("LANGFUSE_BASE_URL", fake.url)
        monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-test")
        monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-test")
        return fake

    yield make
    for fake in made:
        fake.close()


TRACE = "0af7651916cd43dd8448eb211c80319c"


def test_send_score_posts_one_numeric_score_on_the_trace(scores_api):
    fake = scores_api()
    langfuse.send_score(trace_id=TRACE, name="rating", value=4, comment="good")
    [sent] = fake.requests
    assert sent["path"] == "/api/public/scores"
    assert sent["auth"] == "Basic " + base64.b64encode(b"pk-test:sk-test").decode()
    [score] = sent["json"]
    assert score == {
        "traceId": TRACE,
        "name": "rating",
        "value": 4,
        "comment": "good",
        "dataType": "NUMERIC",
    }


def test_send_score_raises_without_retrying_when_langfuse_refuses_it(scores_api):
    fake = scores_api(status=500, body={"error": "down"})
    with pytest.raises(ApiError):
        langfuse.send_score(trace_id=TRACE, name="rating", value=1)
    assert len(fake.requests) == 1


def test_send_score_raises_when_the_score_is_rejected(scores_api):
    rejected = {"accepted": 0, "rejected": 1, "errors": [{"index": 0, "message": "x"}]}
    scores_api(status=207, body=rejected)
    with pytest.raises(RuntimeError, match="rejected"):
        langfuse.send_score(trace_id=TRACE, name="rating", value=1)


def test_send_score_without_keys_raises_and_sends_nothing(scores_api, monkeypatch):
    fake = scores_api()
    monkeypatch.delenv("LANGFUSE_SECRET_KEY")
    with pytest.raises(RuntimeError, match="LANGFUSE_SECRET_KEY"):
        langfuse.send_score(trace_id=TRACE, name="rating", value=1)
    assert fake.requests == []
