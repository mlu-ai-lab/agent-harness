"""Give the simulator a loopback-only way to stop its own F1 fixture."""

import os
import runpy
import signal
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread


class LauncherControl(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        if self.path != "/stop":
            self.send_error(404)
            return
        self.send_response(204)
        self.end_headers()
        os.kill(os.getpid(), signal.SIGTERM)


def main(port_file: Path) -> None:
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
    main(Path(sys.argv[1]))
