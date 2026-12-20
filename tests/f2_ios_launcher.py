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
from time import monotonic, sleep
from urllib.request import Request, urlopen

WEB_ORIGIN = "http://127.0.0.1:3000"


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


def warm_page_assets(html: str) -> None:
    """Fetch the development bundles before WebKit starts hydrating the page."""
    assets = NextAssets()
    assets.feed(html)
    if not assets.paths:
        raise RuntimeError("F1 page did not reference any Next.js assets")

    def fetch(path: str) -> None:
        with urlopen(f"{WEB_ORIGIN}{path}", timeout=30) as response:
            response.read()

    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(fetch, assets.paths))


def prepare_notification_run() -> dict[str, str]:
    """Seed a paused run and warm its destination before starting the simulator."""
    threads = f"{WEB_ORIGIN}/api/harness/threads"
    headers = {"Content-Type": "application/json"}
    with urlopen(Request(threads, data=b"{}", headers=headers), timeout=30) as response:
        thread = json.load(response)["thread_id"]
    runs = f"{threads}/{thread}/runs"
    task = json.dumps({"agent": "lead", "task": "Publish the demo report"}).encode()
    with urlopen(Request(runs, data=task, headers=headers), timeout=30) as response:
        run = json.load(response)["run_id"]

    deadline = monotonic() + 15
    while monotonic() < deadline:
        with urlopen(runs, timeout=5) as response:
            listed = json.load(response)
        if any(item["run_id"] == run and item["status"] == "paused" for item in listed):
            break
        sleep(0.25)
    else:
        raise RuntimeError("The notification fixture run did not pause for approval")

    with urlopen(f"{WEB_ORIGIN}/threads/{thread}?run={run}", timeout=120) as response:
        warm_page_assets(response.read().decode())
    return {"thread_id": thread, "run_id": run}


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
        warm_page_assets(Path(sys.argv[2]).read_text())
    elif sys.argv[1] == "prepare-notification":
        print(json.dumps(prepare_notification_run()))
    else:
        main(Path(sys.argv[1]), sys.argv[2])
