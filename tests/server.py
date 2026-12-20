"""The M2a test kit (#174): a fake OIDC issuer, the API client on the FastAPI app,
a fake secret manager, the previous release's schema, and the helpers the server
tests share.

Each double stands where a port or a protocol already isolates an outside
system: the identity provider (its JWKS over HTTP), `server.auth.Auth`, the
secret manager (`ports.secrets.SecretStore`), Langfuse (`create_app(scores=)`).
None reaches into production code. tests/unit/test_server_testkit.py proves each.
"""

import asyncio
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, LiteralString, cast

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from tests.support import ROOT

# ---- fake_oidc ---------------------------------------------------------------

AUDIENCE = "agent-harness"


@dataclass
class _Key:
    kid: str
    private: Any

    def jwk(self) -> dict:
        public = RSAAlgorithm.to_jwk(self.private.public_key(), as_dict=True)
        return public | {"kid": self.kid, "alg": "RS256", "use": "sig"}


def _rsa() -> Any:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeOIDC:
    """An OIDC issuer in this process: discovery and JWKS over HTTP on 127.0.0.1,
    RS256 tokens for any user, tenant, audience and expiry, and key rotation.

    `config` is the `server.auth.OIDCConfig` a verifier needs. `rotate()` signs
    new tokens with a new key and publishes only that one. `jwks_fetches` counts
    the JWKS requests served.
    """

    def __init__(self, *, audience: str = AUDIENCE, browser_origin: str | None = None):
        self.audience = audience
        self.keys = [_Key("k1", _rsa())]
        self.jwks_fetches = 0
        issuer = self
        if browser_origin is not None:
            from tests.f1_oidc import BrowserOIDC

            browser = BrowserOIDC(self, browser_origin)
        else:
            browser = None

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/.well-known/openid-configuration":
                    body = {"issuer": issuer.issuer, "jwks_uri": issuer.jwks_url}
                    if browser is not None:
                        body.update(browser.discovery())
                elif browser is not None and self.path.startswith("/authorize?"):
                    browser.authorize(self)
                    return
                elif self.path == "/jwks":
                    issuer.jwks_fetches += 1
                    body = {"keys": [issuer.keys[-1].jwk()]}
                else:
                    self.send_error(404)
                    return
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                if browser is not None and self.path == "/token":
                    browser.token(self)
                else:
                    self.send_error(404)

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.issuer = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.jwks_url = f"{self.issuer}/jwks"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def config(self):
        from server.auth import OIDCConfig

        return OIDCConfig(
            issuer=self.issuer, audience=self.audience, jwks_url=self.jwks_url
        )

    def token(
        self,
        user: str,
        tenant: str,
        *,
        audience: str | None = None,
        issuer: str | None = None,
        expires_in: float = 300,
        foreign_key: bool = False,
        claims: Mapping[str, Any] | None = None,
    ) -> str:
        """A signed token for `user` in `tenant`. `foreign_key`: signed by a key
        the JWKS doesn't hold, under the current key's id (a bad signature)."""
        key = self.keys[-1]
        signer = _rsa() if foreign_key else key.private
        now = int(time.time())
        payload = {
            "iss": issuer or self.issuer,
            "aud": audience or self.audience,
            "sub": user,
            "tenant": tenant,
            "iat": now,
            "exp": now + int(expires_in),
        } | dict(claims or {})
        return jwt.encode(payload, signer, algorithm="RS256", headers={"kid": key.kid})

    def headers(self, user: str, tenant: str, **options: Any) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token(user, tenant, **options)}"}

    def rotate(self) -> None:
        self.keys.append(_Key(f"k{len(self.keys) + 1}", _rsa()))

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


# ---- Auth double ----------------------------------------------------------------


class HeaderAuth:
    """A `server.auth.Auth` that trusts `X-Test-User` and `X-Test-Tenant`, so the
    run API's tests (#175) need no identity provider. No header: Unauthorized."""

    def authenticate(self, headers: Mapping[str, str]):
        from server.auth import Caller, Unauthorized

        lowered = {k.lower(): v for k, v in headers.items()}
        user, tenant = lowered.get("x-test-user"), lowered.get("x-test-tenant")
        if not user or not tenant:
            raise Unauthorized("no test user")
        return Caller(user_id=user, tenant_id=tenant, via="api_key")


def trusted_headers(user: str, tenant: str) -> dict[str, str]:
    return {"X-Test-User": user, "X-Test-Tenant": tenant}


# ---- Server-Sent Events -----------------------------------------------------------


@dataclass(frozen=True)
class SSE:
    id: int
    event: str
    data: dict


def parse_sse(text: str) -> list[SSE]:
    """Every event in an SSE body; comments and keep-alives are skipped."""
    events = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        fields: dict[str, list[str]] = {}
        for line in block.split("\n"):
            if not line or line.startswith(":"):
                continue
            name, _, value = line.partition(":")
            fields.setdefault(name, []).append(value.removeprefix(" "))
        if "data" in fields:
            events.append(
                SSE(
                    id=int(fields["id"][0]),
                    event=fields.get("event", ["message"])[0],
                    data=json.loads("\n".join(fields["data"])),
                )
            )
    return events


# ---- api_client ---------------------------------------------------------------------

FINAL = ("done", "stopped", "failed")


@dataclass
class API:
    """The FastAPI app over one Harness, and clients for it.

    In process, `httpx.ASGITransport` returns a stream once it ends (at a pause or
    the run's end), so a dropped stream is the prefix a client kept, and a
    reconnect sends its last id as `Last-Event-ID`.
    """

    harness: Any
    app: Any
    oidc: FakeOIDC | None
    keys: Any = None
    clients: list[httpx.AsyncClient] = field(default_factory=list)

    def client(self, user: str = "alice", tenant: str = "acme") -> httpx.AsyncClient:
        """A client authenticated as `user` in `tenant`: an OIDC token from
        `fake_oidc`, or the test headers when the app trusts them."""
        headers = (
            self.oidc.headers(user, tenant)
            if self.oidc
            else trusted_headers(user, tenant)
        )
        return self._client(headers)

    def anonymous(self, headers: Mapping[str, str] | None = None) -> httpx.AsyncClient:
        return self._client(dict(headers or {}))

    def _client(self, headers: dict[str, str]) -> httpx.AsyncClient:
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url="http://harness.test",
            headers=headers,
            timeout=60,
        )
        self.clients.append(client)
        return client

    @property
    def database(self):
        return self.harness.database

    async def start(self, client, agent: str, task: str, **body: Any):
        """A new thread and a run on it: (thread_id, run_id, status)."""
        made = await client.post("/threads")
        assert made.status_code == 200, made.text
        thread = made.json()["thread_id"]
        started = await client.post(
            f"/threads/{thread}/runs", json={"agent": agent, "task": task} | body
        )
        assert started.status_code == 200, started.text
        return thread, started.json()["run_id"], started.json()["status"]

    async def runs(self, client, thread: str) -> list[dict]:
        listed = await client.get(f"/threads/{thread}/runs")
        assert listed.status_code == 200, listed.text
        return listed.json()

    async def wait(self, client, thread: str, run: str, *statuses: str, timeout=30):
        """The run's listing once its status is one of `statuses`."""
        deadline = time.monotonic() + timeout
        while True:
            for listed in await self.runs(client, thread):
                if listed["run_id"] == run and listed["status"] in statuses:
                    return listed
            if time.monotonic() > deadline:
                raise AssertionError(f"run {run} never reached {statuses}")
            await asyncio.sleep(0.05)

    async def stream(
        self, client, thread: str, run: str, *, last_event_id: int | None = None
    ) -> list[SSE]:
        headers = {} if last_event_id is None else {"Last-Event-ID": str(last_event_id)}
        response = await client.get(
            f"/threads/{thread}/runs/{run}/stream", headers=headers
        )
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("text/event-stream")
        return parse_sse(response.text)

    def outbox_event(self, seq: int) -> dict:
        """The outbox's event number `seq`, through the store's public read."""
        from runtimes.wiring import Backend

        return Backend(self.database).outbox.read(seq - 1)[0]

    def audit(self, tenant_id: str | None = None):
        from runtimes.wiring import Backend

        return Backend(self.database).audit.lines(tenant_id=tenant_id)

    async def close(self) -> None:
        for client in self.clients:
            await client.aclose()


def agent_folder(root: Path, files: Mapping[str, str]) -> Path:
    folder = Path(root) / "agents"
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / f"{name}.md").write_text(text)
    return folder


def service_harness(
    root: Path, files: Mapping[str, str], model, *, database=None, **options
):
    """A Harness on LangGraph over agent `files`, its home under `root`, on
    `database` (a postgresql:// URL) or the home's SQLite file."""
    from agents.harness import Harness

    options.setdefault("runtime", "langgraph")
    return Harness.from_dir(
        agent_folder(root, files),
        model=model,
        home=Path(root) / "home",
        database=database,
        **options,
    )


# ---- gates: hold a run mid-step --------------------------------------------------------


class Gate:
    """Holds a tool call until the test opens it: `entered` is set when a call
    arrives, `opened` lets it finish. Calls through one gate are counted."""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.opened = asyncio.Event()
        self.calls = 0

    async def hold(self) -> None:
        self.calls += 1
        self.entered.set()
        await self.opened.wait()

    def open(self) -> None:
        self.opened.set()


# ---- fake_secret_manager ---------------------------------------------------------------


class FakeSecretManager:
    """A `ports.secrets.SecretStore`: secrets by path, each lookup logged; a path
    in `missing`, or never put, has no secret."""

    def __init__(self, secrets: Mapping[str, str] | None = None):
        self.secrets = dict(secrets or {})
        self.missing: set[str] = set()
        self.lookups: list[str] = []

    def put(self, path: str, value: str) -> None:
        self.secrets[path] = value
        self.missing.discard(path)

    def lose(self, path: str) -> None:
        """From now on, `path` has no secret."""
        self.missing.add(path)

    async def read(self, path: str) -> str | None:
        self.lookups.append(path)
        if path in self.missing:
            return None
        return self.secrets.get(path)


# ---- databases: tables, rows and text on both backends ----------------------------------

# LangGraph's own tables: its checkpointer migrates them itself (ADR 0085).
LANGGRAPH_TABLES = frozenset(
    {
        "checkpoints",
        "checkpoint_blobs",
        "checkpoint_writes",
        "checkpoint_migrations",
        "writes",
    }
)


def is_postgres(database) -> bool:
    return isinstance(database, str) and database.startswith("postgresql://")


def tables(database) -> dict[str, list[tuple[str, str]]]:
    """Every table's columns as (name, declared type), in column order."""
    if is_postgres(database):
        import psycopg

        with psycopg.connect(database) as db:
            rows = db.execute(
                "SELECT table_name, column_name, data_type FROM information_schema.columns"
                " WHERE table_schema = current_schema() ORDER BY table_name, ordinal_position"
            ).fetchall()
        found: dict[str, list[tuple[str, str]]] = {}
        for table, column, kind in rows:
            found.setdefault(table, []).append((column, kind))
        return found
    with sqlite3.connect(database) as db:
        names = [
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
                " AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        return {
            name: [(r[1], r[2]) for r in db.execute(f'PRAGMA table_info("{name}")')]
            for name in names
        }


def rows(database, table: str, columns: list[str] | None = None) -> list[tuple]:
    """`table`'s rows (only `columns` when given), sorted, values as text."""
    chosen = "*" if columns is None else ", ".join(f'"{c}"' for c in columns)
    query = f'SELECT {chosen} FROM "{table}"'
    if is_postgres(database):
        import psycopg

        with psycopg.connect(database) as db:
            found = db.execute(cast(LiteralString, query)).fetchall()
    else:
        with sqlite3.connect(database) as db:
            found = db.execute(query).fetchall()
    return sorted(tuple(_text(v) for v in row) for row in found)


def _text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, (bytes, memoryview)):
        return bytes(value).decode(errors="replace")
    return str(value)


def database_text(database) -> dict[str, str]:
    """Every table's rows as one text per table, for leak searches."""
    return {
        table: "\n".join(" ".join(str(v) for v in row) for row in rows(database, table))
        for table in tables(database)
    }


def leaks(values, database, **places: object) -> dict[str, list[str]]:
    """Where any of `values` appears: in a table of `database`, or in `places`
    (JSON values or strings)."""
    found: dict[str, list[str]] = {}
    blobs = {f"table:{t}": text for t, text in database_text(database).items()}
    blobs |= {
        label: place if isinstance(place, str) else json.dumps(place, default=str)
        for label, place in places.items()
    }
    for where, blob in blobs.items():
        hits = [v for v in values if v in blob]
        if hits:
            found[where] = hits
    return found


# ---- previous_schema -------------------------------------------------------------------

PREVIOUS = Path(__file__).parent / "contract" / "schemas" / "previous"


@dataclass
class PreviousSchema:
    """Every store's tables as the last release created them, with sample rows
    (tests/contract/schemas/previous/README.md says which release)."""

    database: Path | str
    backend: str

    @property
    def tables(self) -> dict[str, list[tuple[str, str]]]:
        return tables(self.database)

    def rows(self) -> dict[str, list[tuple]]:
        """Every table's rows as loaded, by table."""
        return {table: rows(self.database, table) for table in self.tables}


def load_previous(backend: str, database) -> PreviousSchema:
    """Create the previous release's tables and rows in `database`: a fresh SQLite
    file, or a postgresql:// URL naming a fresh schema."""
    script = (PREVIOUS / f"{backend}.sql").read_text()
    if backend == "postgres":
        import psycopg

        with psycopg.connect(database, autocommit=True) as db:
            db.execute(cast(LiteralString, script))
    else:
        with sqlite3.connect(database) as db:
            db.executescript(script)
    return PreviousSchema(database=database, backend=backend)


# ---- a server in its own process (kills, J4) ---------------------------------------------


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@dataclass
class ServerProcess:
    """tests/server_app.py under uvicorn, in its own process: `url` once it listens,
    `kill()` with SIGKILL (a crash), `start()` again on the same folder and port."""

    folder: Path
    scenario: str
    database: str | None = None
    port: int = field(default_factory=free_port)
    process: subprocess.Popen | None = None
    env: dict[str, str] = field(default_factory=dict)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self, crash: str | None = None) -> str:
        env = {k: v for k, v in os.environ.items() if k != "CRASH_AT"} | self.env
        if crash:
            env["CRASH_AT"] = crash
        command = [
            sys.executable,
            "-m",
            "tests.server_app",
            str(self.folder),
            self.scenario,
            str(self.port),
            *([] if self.database is None else [self.database]),
        ]
        log = (Path(self.folder) / "server.log").open("ab")
        self.process = subprocess.Popen(
            command, cwd=ROOT, env=env, stdout=log, stderr=log
        )
        deadline = time.monotonic() + 60
        while True:
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.1).close()
                return self.url
            except OSError:
                code = self.process.poll()
                if code is not None or time.monotonic() > deadline:
                    raise RuntimeError(self.log()) from None
                time.sleep(0.05)

    def log(self) -> str:
        path = Path(self.folder) / "server.log"
        return path.read_text(errors="replace") if path.exists() else ""

    def kill(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.kill()
            self.process.wait()

    def stub(self) -> None:
        """Raise here a stub's NotImplementedError the server process logged."""
        for line in self.log().splitlines():
            if "NotImplementedError" in line:
                raise NotImplementedError(line.strip())
