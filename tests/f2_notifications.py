"""Run fixtures and a process-safe observation point for the F2 sender contract."""

import json
import os
import sys
from pathlib import Path

from agents.tools import tool
from kernel.ports import ModelFailure
from server.notifications import Notification, NotificationDelivery
from tests.support import ExecutionLog, ScriptedModel, final, response

KINDS = ("approval", "answer", "finished", "failed")
ALL_ENABLED = dict.fromkeys(KINDS, True)
DEVICE = "aa" * 32
REGISTER = "/notifications/devices"
CRASH_EXIT = 91
AGENT_FILES = {
    "lead": """---
description: F2 notification scenarios
tools: [publish]
ask_user: true
---
Respond to the test task.
"""
}


@tool(risk="write", approval=True)
def publish() -> str:
    """Publish the report."""
    return "Published"


def scripted_model():
    def first(request):
        task = json.dumps(request.messages)
        if "Scenario approval" in task:
            return response(calls=[("publish", "publish", {})])
        if "Scenario answer" in task:
            return response(calls=[("ask", "ask_user", {"question": "Which report?"})])
        if "Scenario failed" in task:
            raise ModelFailure("permanent", "Scripted failure")
        assert "Scenario finished" in task
        return final("Report ready")

    return ScriptedModel({("llm:0",): first})


async def run_event(api, caller, kind):
    thread, run, _ = await api.start(caller, "lead", f"Scenario {kind}")
    status = {
        "approval": "paused",
        "answer": "paused",
        "finished": "done",
        "failed": "failed",
    }
    await api.wait(caller, thread, run, status[kind])
    return run


class FakeSender:
    """A fake provider that durably accepts a stable send ID once."""

    def __init__(self, path: Path, *, crash: str = ""):
        self.path = path
        self.log = ExecutionLog(path)
        self.attempts = ExecutionLog(path.with_suffix(".attempts"))
        self.crash = crash

    def sends(self):
        return (
            [json.loads(line) for line in self.path.read_text().splitlines()]
            if self.path.exists()
            else []
        )

    def send(self, notification: Notification) -> None:
        self.attempts.append(notification.run_id)
        if self.crash == "before":
            os._exit(CRASH_EXIT)
        if all(row["id"] != notification.id for row in self.sends()):
            self.log.append(
                json.dumps(
                    {
                        "id": notification.id,
                        "run_id": notification.run_id,
                        "kind": notification.kind,
                        "device_token": notification.device_token,
                    }
                )
            )
        if self.crash == "after":
            os._exit(CRASH_EXIT)


async def register(caller, token=DEVICE):
    return await caller.post(REGISTER, json={"device_token": token})


def main():
    database, path, crash = sys.argv[1:]
    location = database if database.startswith("postgresql://") else Path(database)
    delivery = NotificationDelivery(
        location, sender=FakeSender(Path(path), crash=crash), enabled=ALL_ENABLED
    )
    delivery.deliver_pending()


if __name__ == "__main__":
    main()
