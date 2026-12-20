"""Loopback simulator controls for push injection and the scripted F1 outage."""

import json
import os
import runpy
import signal
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.request import urlopen


class NextAssets(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.paths: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if (tag, name) in {("script", "src"), ("link", "href")} and (
                value and value.startswith("/_next/static/")
            ):
                self.paths.add(value)


def warm_page_assets(page: Path) -> None:
    """Fetch the development bundles before WebKit starts hydrating the page."""
    assets = NextAssets()
    assets.feed(page.read_text())
    if not assets.paths:
        raise RuntimeError("F1 page did not reference any Next.js assets")

    def fetch(path: str) -> None:
        with urlopen(f"http://127.0.0.1:3000{path}", timeout=30) as response:
            response.read()

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(fetch, assets.paths))


class LauncherControl(BaseHTTPRequestHandler):
    simulator: str

    def do_POST(self) -> None:
        if self.path == "/push":
            payload = self.rfile.read(int(self.headers["Content-Length"]))
            data = json.loads(payload)
            push = {
                "aps": {
                    "alert": {
                        "title": "Agent Harness",
                        "body": "A run needs your approval.",
                    }
                },
                "thread_id": data["thread_id"],
                "run_id": data["run_id"],
            }
            result = subprocess.run(
                [
                    "xcrun",
                    "simctl",
                    "push",
                    self.simulator,
                    "com.agentharness.harnessshell-ios",
                    "-",
                ],
                input=json.dumps(push),
                text=True,
                check=False,
                timeout=20,
            )
            self.send_response(204 if result.returncode == 0 else 502)
            self.end_headers()
            return
        if self.path != "/stop":
            self.send_error(404)
            return
        self.send_response(204)
        self.end_headers()
        os.kill(os.getpid(), signal.SIGTERM)


def main(port_file: Path, simulator: str) -> None:
    LauncherControl.simulator = simulator
    with ThreadingHTTPServer(("127.0.0.1", 0), LauncherControl) as control:
        thread = Thread(target=control.serve_forever, daemon=True)
        thread.start()
        try:
            port_file.write_text(str(control.server_port))
            runpy.run_module("scripts.web_dev", run_name="__main__")
        finally:
            control.shutdown()
            thread.join()


if __name__ == "__main__":
    if sys.argv[1] == "warm":
        warm_page_assets(Path(sys.argv[2]))
    else:
        main(Path(sys.argv[1]), sys.argv[2])
