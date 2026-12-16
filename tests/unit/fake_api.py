"""A local HTTP server that stands in for a provider's API: each POST gets the next
scripted (status, reply) reply, a JSON body or an `SSE` stream, and every request is
kept for the test to read."""

import json
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


@dataclass
class Seen:
    path: str
    headers: dict[str, str]
    body: Any
    raw: bytes


@dataclass(frozen=True)
class SSE:
    """A server-sent event stream: (event name, JSON data) pairs."""

    events: list[tuple[str, Any]]

    def encode(self) -> bytes:
        return "".join(
            f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in self.events
        ).encode()


@dataclass
class FakeAPI:
    replies: list[tuple[int, Any]]
    requests: list[Seen] = field(default_factory=list)

    def __post_init__(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                headers = {k.lower(): v for k, v in self.headers.items()}
                fake.requests.append(Seen(self.path, headers, json.loads(raw), raw))
                status, reply = fake.replies.pop(0)
                if isinstance(reply, SSE):
                    kind, data = "text/event-stream", reply.encode()
                else:
                    kind, data = "application/json", json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
