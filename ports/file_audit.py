"""Local JSON Lines implementation of the R1 audit-sink port."""

import fcntl
import json
import os
import time
from dataclasses import asdict
from pathlib import Path

from contract.audit import AuditEvent


class FileAudit:
    def __init__(self, path: Path):
        self.path = path

    def emit(self, event: AuditEvent) -> None:
        line = (
            json.dumps({"at": time.time(), **asdict(event)}, separators=(",", ":"))
            + "\n"
        )
        fd = os.open(
            self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(fd, "a", encoding="utf-8") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())

    @staticmethod
    def read(path: Path) -> list[dict]:
        with path.open(encoding="utf-8") as stream:
            fcntl.flock(stream, fcntl.LOCK_SH)
            return [json.loads(line) for line in stream]
