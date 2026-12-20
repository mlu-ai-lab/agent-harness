"""F1 fixtures over the real run API. Only the model and app sessions are doubles."""

import json
from dataclasses import dataclass, field

import httpx

from agents.tools import tool
from tests.support import ScriptedModel, final, response

SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}
TARGET = {"type": "string"}
ACT_SCHEMA = SCHEMA | {"properties": {"target": TARGET}, "required": ["target"]}


def offer(name, parameters=SCHEMA):
    return {"name": name, "description": f"Perform {name}", "parameters": parameters}


@tool
def lookup() -> str:
    """Read a server-side record."""
    return "server record"


def agent_files(*, timeout=None, approval=None, declared=True):
    settings = "client_tools: [snapshot, act, query]\n" if declared else ""
    if timeout is not None:
        settings += f"client_tool_timeout_s: {timeout}\n"
    if approval is not None:
        settings += f"client_tool_approval: {str(approval).lower()}\n"
    return {
        "lead": f"---\ndescription: F1 fixture\ntools: [lookup]\n{settings}---\nUse the available tools.\n"
    }


def client_model(name=None):
    if name is None:
        return ScriptedModel({("llm:0",): final("No UI call planned")})
    args = {"target": "report"} if name == "act" else {}
    return ScriptedModel(
        {
            ("llm:0",): response(
                text="Checking the page.", calls=[("browser-call", name, args)]
            ),
            ("llm:1",): final("Continued the same run"),
        }
    )


@dataclass
class AppSession:
    http: httpx.AsyncClient
    session_id: str
    executions: list[str] = field(default_factory=list)

    @property
    def headers(self):
        # One transport identity per connected app, under the same S3 principal.
        return {"X-Client-Session": self.session_id}

    async def start(self, run_list, tools):
        return await self.http.post(
            run_list,
            headers=self.headers,
            json={
                "agent": "lead",
                "task": "Check the page",
                "tools": tools,
            },
        )

    async def reply(self, run_url, call_id, content, *, error=None):
        return await self.http.post(
            run_url + "/resume",
            headers=self.headers,
            json={
                "messages": [
                    {
                        "id": f"{self.session_id}-reply",
                        "role": "tool",
                        "toolCallId": call_id,
                        "content": content,
                    }
                    | ({"error": error} if error is not None else {})
                ],
            },
        )

    async def pending(self, thread, run):
        reply = await self.http.get(
            f"/threads/{thread}/runs/{run}/stream",
            headers=self.headers,
        )
        assert reply.status_code == 200, reply.text
        from tests.server import parse_sse

        return parse_sse(reply.text)


def wire_call(events, name):
    [call] = [
        e.data
        for e in events
        if e.event == "TOOL_CALL_START" and e.data["toolCallName"] == name
    ]
    return call["toolCallId"]


def tool_results(harness, run, name):
    return [e.result for e in harness.record(run).effects if e.kind == f"tool:{name}"]


def shown_result(model):
    return json.dumps(model.requests[-1].messages)


def client_tool_actions(events, call_id):
    return [
        e.data["value"]
        for e in events
        if e.event == "CUSTOM"
        and e.data["name"] == "client_tool_execution"
        and e.data["value"]["toolCallId"] == call_id
    ]
