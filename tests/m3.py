"""The M3 kit (#216, ADR 0117): synthetic news data, cited answers, a fake
Braintrust, counting doubles and run records for the data agent and eval tests.

No company data anywhere (ADR 0111): the news site is fictional, people are fake
(`example.com`, fiction-range numbers), and the GA4 rows are the public sample's
schema with made-up values.
"""

import csv
import gzip
import json
import statistics
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from contract.data import QueryResult
from contract.records import SCHEMA_VERSION, EffectRecord, RunRecord, SideEffectRecord
from contract.version import VersionStamp
from kernel.effects import Usage

ROOT = Path(__file__).resolve().parents[1]
DIMENSIONS = ("section", "device", "region", "source")
MEASURES = ("sessions", "page_views", "users", "impressions", "clicks")
# P7's local model for tests and CI (ADR 0116): small, no key, cached in CI.
LOCAL_EMBEDDING_MODEL = "sentence-transformers:all-MiniLM-L6-v2"
LOCAL_EMBEDDING_REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
LOCAL_EMBEDDING_DIMENSION = 384

# ---- news_data ----------------------------------------------------------------


@dataclass
class NewsData:
    folder: Path
    truth: dict[str, Any]

    def rows(self, name: str = "traffic") -> list[dict[str, str]]:
        return read_csv(self.folder / f"{name}.csv")


def make_news_data(root: Path, cause: str | None = None, *, seed: int = 7) -> NewsData:
    """`scripts/news_data.py` with `seed` and `cause`, in a folder of its own."""
    from scripts.news_data import generate

    folder = Path(root) / f"news-{seed}-{cause or 'baseline'}"
    generate(seed, cause, folder)
    return NewsData(folder, json.loads((folder / "truth.json").read_text()))


def read_csv(path: Path) -> list[dict[str, str]]:
    with Path(path).open(newline="") as stream:
        return list(csv.DictReader(stream))


def metric_value(rows: list[dict[str, str]], metric: str) -> float:
    """A measure's sum, or "<a>/<b>"'s ratio of sums, over `rows`."""
    top, _, bottom = metric.partition("/")
    numerator = sum(float(r[top]) for r in rows)
    if not bottom:
        return numerator
    denominator = sum(float(r[bottom]) for r in rows)
    return numerator / denominator if denominator else 0.0


def daily_means(
    rows: list[dict[str, str]], metric: str, start: str, where=lambda r: True
) -> tuple[float, float]:
    """The metric's mean over days before `start`, and from `start` on, over the
    rows `where` keeps."""
    days: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        if where(row):
            days[row["date"]].append(row)
    before = [metric_value(v, metric) for d, v in days.items() if d < start]
    after = [metric_value(v, metric) for d, v in days.items() if d >= start]
    return statistics.fmean(before), statistics.fmean(after)


def change(rows, metric, start, where=lambda r: True) -> float:
    """after / before - 1 for the metric's daily mean."""
    before, after = daily_means(rows, metric, start, where)
    return after / before - 1 if before else 0.0


def middle_date(rows: list[dict[str, str]]) -> str:
    dates = sorted({r["date"] for r in rows})
    return dates[len(dates) // 2]


# ---- the GA4 public sample's schema (BigQuery export), flattened with "_" -------

# The GA4 BigQuery export's fields (developers.google.com/analytics/bigquery/export-schema),
# nested names joined with "_"; event_params and user_properties keys become
# param_<key> and user_<key>. A slice may keep any subset, nothing else.
GA4_FIELDS = frozenset(
    {
        "event_date",
        "event_timestamp",
        "event_name",
        "event_previous_timestamp",
        "event_value_in_usd",
        "event_bundle_sequence_id",
        "event_server_timestamp_offset",
        "user_id",
        "user_pseudo_id",
        "user_first_touch_timestamp",
        "user_ltv_revenue",
        "user_ltv_currency",
        "device_category",
        "device_mobile_brand_name",
        "device_mobile_model_name",
        "device_mobile_marketing_name",
        "device_mobile_os_hardware_model",
        "device_operating_system",
        "device_operating_system_version",
        "device_vendor_id",
        "device_advertising_id",
        "device_language",
        "device_is_limited_ad_tracking",
        "device_time_zone_offset_seconds",
        "device_web_info_browser",
        "device_web_info_browser_version",
        "geo_continent",
        "geo_sub_continent",
        "geo_country",
        "geo_region",
        "geo_city",
        "geo_metro",
        "app_info_id",
        "app_info_version",
        "traffic_source_name",
        "traffic_source_medium",
        "traffic_source_source",
        "stream_id",
        "platform",
        "ecommerce_total_item_quantity",
        "ecommerce_purchase_revenue_in_usd",
        "ecommerce_purchase_revenue",
        "ecommerce_refund_value_in_usd",
        "ecommerce_refund_value",
        "ecommerce_shipping_value_in_usd",
        "ecommerce_shipping_value",
        "ecommerce_tax_value_in_usd",
        "ecommerce_tax_value",
        "ecommerce_unique_items",
        "ecommerce_transaction_id",
        "items_item_id",
        "items_item_name",
        "items_item_brand",
        "items_item_variant",
        "items_item_category",
        "items_price_in_usd",
        "items_price",
        "items_quantity",
        "items_item_revenue_in_usd",
        "items_item_revenue",
        "items_coupon",
        "items_affiliation",
        "items_item_list_name",
        "items_promotion_name",
    }
)


def is_ga4_column(name: str) -> bool:
    return name in GA4_FIELDS or name.startswith(("param_", "user_"))


def tiny_ga4(folder: Path) -> Path:
    """A tiny file in the GA4 schema with made-up values (U73's synthetic leg)."""
    folder.mkdir(parents=True, exist_ok=True)
    columns = [
        "event_date",
        "event_name",
        "user_pseudo_id",
        "device_category",
        "geo_country",
        "traffic_source_source",
        "ecommerce_purchase_revenue_in_usd",
    ]
    rows = [
        ["20210101", "page_view", "1001.01", "desktop", "Australia", "google", ""],
        ["20210101", "purchase", "1001.01", "desktop", "Australia", "google", "42.5"],
        ["20210102", "page_view", "1002.02", "mobile", "Canada", "(direct)", ""],
        ["20210102", "page_view", "1003.03", "tablet", "Japan", "newsletter", ""],
    ]
    path = folder / "events.csv"
    with path.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(columns)
        writer.writerows(rows)
    return path


# ---- cited_answers ------------------------------------------------------------

Q_SOURCES = "a1b2c3d4e5f6"  # a sql result's id, as the data block would give it
Q_TOTAL = "0f9e8d7c6b5a"
AT = "2026-12-01T09:30:00Z"


@dataclass
class CitedAnswers:
    """Fixed `sql` results and answers over them (U79). Each answer names the
    numbers the checker must flag and why; `task` holds numbers that are exempt."""

    task: str = "Why did sessions drop 40% in November 2026 across the 6 sections?"
    queries: dict[str, QueryResult] = field(default_factory=dict)

    def __post_init__(self):
        self.queries = {
            Q_SOURCES: QueryResult(
                query_id=Q_SOURCES,
                tables=["traffic"],
                at=AT,
                columns=["source", "before", "after", "drop"],
                rows=[
                    ["newsletter", 12840, 3210, 0.7497],
                    ["search", 40210.5, 39876.25, 0.0083],
                ],
                row_count=2,
                truncated=False,
            ),
            Q_TOTAL: QueryResult(
                query_id=Q_TOTAL,
                tables=["traffic"],
                at=AT,
                columns=["sessions"],
                rows=[[1234567]],
                row_count=1,
                truncated=False,
            ),
        }

    # Every number cited and held by its query at the precision shown: thousands
    # separators, a decimal, a percentage rounded from the query's fraction.
    good = (
        f"Newsletter sessions fell from 12,840 [q:{Q_SOURCES}] to 3,210 [q:{Q_SOURCES}]"
        f" a day, a 75% [q:{Q_SOURCES}] drop, while search held at 40,210.5"
        f" [q:{Q_SOURCES}]. The site had 1,234,567 [q:{Q_TOTAL}] sessions in all."
    )
    # Dates, times and the task's own numbers need no citation.
    exempt = (
        f"From 1 November 2026 (2026-11-01, at 09:30) sessions fell 40% across the"
        f" 6 sections: newsletter fell to 3,210 [q:{Q_SOURCES}] a day."
    )
    uncited = f"Newsletter sessions fell from 12,840 [q:{Q_SOURCES}] to 3,210 a day."
    unknown = "Newsletter sessions fell to 3,210 [q:ffffffffffff] a day."
    miscopied = f"Newsletter sessions fell to 3,201 [q:{Q_SOURCES}] a day."
    # 0.7497 is 75% and 75.0%, but not 74.9%.
    rounded_ok = f"A 75.0% [q:{Q_SOURCES}] drop."
    rounded_bad = f"A 74.9% [q:{Q_SOURCES}] drop."
    # 3,210 / 12,840 = 25%: arithmetic the query didn't do.
    arithmetic = f"Newsletter kept 25% [q:{Q_SOURCES}] of its sessions."
    metric = "Click-through rate is counted over 7 [metric:ctr_7d] days."

    def sql_results(self) -> dict[str, dict]:
        return {q: r.model_dump(mode="json") for q, r in self.queries.items()}


# ---- counting doubles -----------------------------------------------------------


class CountingEngine:
    """A QueryEngine that counts queries and passes them on (a replay calls none)."""

    def __init__(self, inner):
        self.inner, self.queries = inner, []

    def query(self, sql, *, max_rows, timeout_s):
        self.queries.append(sql)
        return self.inner.query(sql, max_rows=max_rows, timeout_s=timeout_s)

    def tables(self):
        return self.inner.tables()


class CountingEmbedder:
    """An Embedder that counts calls and passes them on."""

    def __init__(self, inner):
        self.inner, self.model, self.calls = inner, inner.model, []

    async def embed(self, texts):
        self.calls.append(list(texts))
        return await self.inner.embed(texts)


class KeywordEmbedder:
    """A deterministic bag-of-words Embedder over a fixed vocabulary, for tests
    that need an embedder but not the local model's numbers."""

    model = "test:keywords"

    def __init__(self, vocabulary):
        self.vocabulary = [w.lower() for w in vocabulary]
        self.calls = []

    async def embed(self, texts):
        self.calls.append(list(texts))
        return [
            [float(text.lower().count(word)) for word in self.vocabulary]
            for text in texts
        ]


# ---- run records ---------------------------------------------------------------

STAMP = VersionStamp(
    agent="analyst",
    prompt_hash="0" * 64,
    model="scripted",
    tool_schemas={"sql": "1" * 64},
    skills={},
    state_version=2,
)


def effect(path, kind, arguments=None, result=None, *, attempts=1, cost=None):
    return EffectRecord(
        path=path,
        kind=kind,
        arguments=arguments,
        result=result,
        attempts=attempts,
        cost_usd=cost,
    )


def run_record(**changes) -> RunRecord:
    """A finished run's record: two model calls, a `sql` call and a `publish`
    the ledger committed; `changes` replace fields."""
    fields: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "thread_id": "t-1",
        "run_id": "r-1",
        "trace_id": "0af7651916cd43dd8448eb211c80319c",
        "user_id": "alice",
        "tenant_id": "acme",
        "input": "Why did sessions drop?",
        "answer": {"cause": "source_off", "drop": 0.75, "start": "2026-11-01"},
        "citations": [],
        "effects": [
            effect("llm:0", "llm", cost=Decimal("0.01")),
            effect("tool:0.0", "tool:sql", {"query": "SELECT 1"}, {"rows": [[1]]}),
            effect(
                "tool:1.0", "tool:publish", {"channel": "news"}, "published", attempts=2
            ),
            effect("llm:1", "llm", cost=Decimal("0.01")),
        ],
        "outcome": [
            SideEffectRecord(
                path="tool:1.0", tool="publish", status="done", idempotency_key="k-1"
            )
        ],
        "stamps": [STAMP],
        "usage": Usage(input=200, output=40, cost_usd=Decimal("0.02")),
        "status": "done",
    }
    fields.update(changes)
    return RunRecord(**fields)


# ---- fake_braintrust --------------------------------------------------------------


class FakeBraintrust:
    """An in-process HTTP server standing in for Braintrust's API: answers the
    SDK's login, project and experiment calls, and records every row posted to
    `/logs3`. `failing = True` makes every call a 500."""

    def __init__(self):
        self.requests: list[tuple[str, str, Any]] = []
        self.failing = False
        self._lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def _body(self):
                size = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(size) if size else b""
                if self.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                try:
                    return json.loads(raw) if raw else None
                except ValueError:
                    return raw.decode(errors="replace")

            def _reply(self, method, body):
                with fake._lock:
                    fake.requests.append((method, self.path, body))
                if fake.failing:
                    self.send_response(500)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = json.dumps(fake._answer(self.path)).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._reply("GET", None)

            def do_POST(self):
                self._reply("POST", self._body())

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def _answer(self, path: str) -> Any:
        if "login" in path:
            org = {"id": "org-1", "name": "test-org", "api_url": self.url}
            return {"org_info": [org | {"proxy_url": self.url, "git_metadata": None}]}
        if path.startswith("/v1/project"):
            return {"id": "project-1", "name": "harness", "org_id": "org-1"}
        if path.startswith("/v1/experiment"):
            return {
                "id": "experiment-1",
                "name": "experiment",
                "project_id": "project-1",
                "created": "2026-12-01T00:00:00Z",
            }
        return {}

    def reset(self) -> None:
        with self._lock:
            self.requests.clear()
        self.failing = False

    def rows(self) -> list[dict[str, Any]]:
        """Every row posted to /logs3, merged by id (the SDK may send a row in parts)."""
        merged: dict[str, dict[str, Any]] = {}
        with self._lock:
            posted = [b for m, p, b in self.requests if p.startswith("/logs3")]
        for body in posted:
            for row in (body or {}).get("rows", []):
                merged.setdefault(row.get("id", str(len(merged))), {}).update(row)
        return list(merged.values())

    def wait_rows(self, count: int, *, timeout_s: float = 10.0) -> list[dict[str, Any]]:
        import time

        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline and len(self.rows()) < count:
            time.sleep(0.05)
        return self.rows()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def iso(day: date) -> str:
    return day.isoformat()


# ---- a recorded run for E1 (U80, RR1) ---------------------------------------------

RECORD_FILES = {
    "lead": """---
description: Investigates
tools: [sql, publish]
delegates: [helper]
---
Investigate, then publish.
""",
    "helper": """---
description: Queries
tools: [sql]
---
Query.
""",
}
RECORD_TASK = "Why did newsletter sessions drop?"
RECORD_ANSWER = f"Newsletter sessions fell to 3,210 [q:{Q_SOURCES}] a day."


def record_tools(result: str | None = None):
    """`sql` serving cited_answers' source query (or `result`), and `publish`, a
    write tool that needs approval."""
    from agents.tools import tool

    served = result or json.dumps(CitedAnswers().sql_results()[Q_SOURCES])

    @tool
    def sql(query: str) -> str:
        """Run one read-only SELECT."""
        return served

    @tool(risk="write", approval=True)
    def publish(text: str) -> str:
        """Publish a finding."""
        return "published"

    return [sql, publish]


def record_script(answer: str = RECORD_ANSWER):
    from tests.support import final, response

    return {
        ("llm:0",): response(
            calls=[
                ("call_0", "ask_helper", {"task": "query the sources"}),
                ("call_1", "sql", {"query": "SELECT source FROM traffic"}),
            ]
        ),
        ("agent:0.0", "llm:0"): response(
            calls=[("call_0", "sql", {"query": "SELECT 1 AS one"})]
        ),
        ("agent:0.0", "llm:1"): final("queried"),
        ("llm:1",): response(
            calls=[("call_2", "publish", {"text": "newsletter down"})]
        ),
        ("llm:2",): final(answer),
    }


async def recorded_run(
    root: Path, *, files=None, sinks=(), tools=None, answer=RECORD_ANSWER, **options
):
    """The E1 scenario on LangGraph: a sub-agent, two `sql` calls, an approval
    (paused, then approved by a fresh Harness) and a cited answer. Returns the
    second Harness and the finished status."""
    from agents.harness import Harness
    from kernel.ports import Finished, Paused
    from tests.blocks import agent_files
    from tests.support import ScriptedModel

    folder = agent_files(root, files or RECORD_FILES)
    tools = tools or record_tools()

    def build():
        return Harness.from_dir(
            folder,
            model=ScriptedModel(record_script(answer)),
            tools=tools,
            runtime="langgraph",
            home=Path(root) / "home",
            record_sinks=list(sinks),
            **options,
        )

    from kernel.context import RunContext

    context = RunContext(user_id="alice", tenant_id="acme")
    paused = await build().run("lead", RECORD_TASK, thread="t1", context=context)
    assert isinstance(paused, Paused), paused
    again = build()
    done = await again.resume(
        paused, {r.approval_id: Harness.approve(r, "Mi") for r in paused.requests}
    )
    assert isinstance(done, Finished) and done.result.status == "done", done
    return again, done


class ListSink:
    """A RecordSink that keeps what it is given; `fail` makes it raise."""

    def __init__(self, *, fail: bool = False):
        self.records: list[tuple[RunRecord, tuple]] = []
        self.fail = fail

    def export(self, record, scores=()):
        if self.fail:
            raise RuntimeError("the sink is down")
        self.records.append((record, tuple(scores)))
