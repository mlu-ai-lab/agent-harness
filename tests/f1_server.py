"""Local harness processes for X21 and the Playwright cases."""

import asyncio
import json
import os
import socket
import sys
import time
from pathlib import Path

from agents.tools import tool
from tests.f1 import agent_files, client_model, lookup
from tests.server import FakeOIDC, service_harness
from tests.support import ExecutionLog, ScriptedModel, final, response
from tests.workers import FakeClock


def f1_harness(folder, database=None):
    return service_harness(
        folder,
        agent_files(),
        client_model("act"),
        database=database,
        tools=[lookup],
    )


def scripted_browser_model(folder):
    """One script per user task. Gate effects live behind the fake tool port."""

    def task_of(request):
        return json.dumps(request.messages[:2])

    def act(call_id, target, operation, value=None):
        args = {"target": target, "operation": operation}
        if value is not None:
            args["value"] = value
        return response(calls=[(call_id, "act", args)])

    snapshot = response(calls=[("read", "snapshot", {})])
    query = response(calls=[("visible-state", "query", {"target": "report-view"})])
    summary = act("summary", "report-view", "choose", "Summary")
    details = act("details", "report-view", "choose", "Details")
    approval = response("Ready for approval. ", [("publish", "publish_report", {})])
    chat = response(
        "Preparing the report. ", [("wait", "wait_for_browser", {"stage": "open"})]
    )
    later = response(
        calls=[("wait-for-tab", "wait_for_browser", {"stage": "later-act"})]
    )

    def ui_result(request, expected):
        # Inspect the model's actual transcript for structured tool results.
        from contract.messages import Msg, ToolResultPart

        results = [
            part.model_dump(mode="json")
            for message in request.messages
            for part in Msg.model_validate(message).parts
            if isinstance(part, ToolResultPart)
        ]
        assert expected.lower() in json.dumps(results).lower(), results

    def check_components(request):
        for expected in ("report-view", "Summary", "invalid_target", "stale_target"):
            ui_result(request, expected)
        return final("UI tools checked")

    def check_uncertain(request):
        ui_result(request, "unknown_outcome")
        return final("Report journey complete")

    scripts = {
        "History check": [final("History check complete")],
        "Stream a report": [chat, approval, final("Stream complete")],
        "Review the report": [
            response(
                calls=[
                    ("question", "ask_user", {"question": "What is the report name?"})
                ]
            ),
            approval,
            final("Review complete"),
        ],
        "Drive the report component": [
            snapshot,
            summary,
            query,
            act("title", "report-title", "type", "Quarterly report"),
            act("totals", "show-totals", "click"),
            act("invalid", "Message", "type", "This must stay outside the chat input"),
            act("stale", "expired-component", "choose", "Details"),
            check_components,
        ],
        "Exercise the disconnected act": [
            snapshot,
            summary,
            query,
            later,
            details,
            check_uncertain,
        ],
        "Run the report journey": [
            chat,
            approval,
            snapshot,
            summary,
            query,
            later,
            details,
            check_uncertain,
        ],
    }

    def play(request):
        task = task_of(request)
        [script] = [steps for name, steps in scripts.items() if name in task]
        step = script[int(request.path[-1].split(":")[1])]
        return step(request) if callable(step) else step

    return ScriptedModel(
        {(f"llm:{index}",): play for index in range(max(map(len, scripts.values())))},
        ExecutionLog(folder / "browser-executions.log"),
    )


def browser_harness(folder, mode):
    @tool
    async def wait_for_browser(stage: str) -> str:
        """Wait for the browser test fixture at stage open or later-act."""
        if stage not in {"open", "later-act"}:
            raise ValueError("Unknown browser gate")
        while not (folder / stage).exists():
            await asyncio.sleep(0.05)
        return "Browser ready"

    @tool(risk="write", approval=True)
    def publish_report() -> str:
        """Publish the report."""
        ExecutionLog(folder / "browser-executions.log").append("publish")
        return "Report published"

    browser_prompt = """---
description: F1 browser journey
tools: [wait_for_browser, publish_report]
ask_user: true
client_tools: [snapshot, act, query]
client_tool_timeout_s: 10
---
If asked for the report journey, say you are preparing it and call wait_for_browser with stage "open". Publish the report,
then inspect the report component and select Summary. Query the selected state.
Call wait_for_browser with stage "later-act". On a separate act, select Details. After the app becomes unavailable, finish
with "Report journey complete" and do not retry the last action.
"""
    if mode == "live":
        from ports.model import PydanticAIModel

        if not os.environ.get("OPENAI_API_KEY"):
            raise RuntimeError("L7 requires OPENAI_API_KEY")
        model = PydanticAIModel(os.environ.get("F1_LIVE_MODEL", "openai:gpt-6.2-sol"))
    elif mode == "scripted":
        model = scripted_browser_model(folder)
    else:
        raise ValueError(f"Unknown F1 model mode {mode!r}")
    return service_harness(
        folder,
        {"lead": browser_prompt},
        model,
        tools=[wait_for_browser, publish_report],
    )


def main(argv, *, app_factory=None):
    import uvicorn

    from contract.tenancy import APIKey
    from runtimes.wiring import Backend
    from server.app import create_app
    from server.auth import Authenticator, OIDCVerifier, StoredAPIKeys, digest

    folder, mode, web_origin = Path(argv[0]), argv[1], argv[2]
    issuer = FakeOIDC(browser_origin=web_origin)
    harness = browser_harness(folder, mode)
    try:
        rows = Backend(harness.database).api_keys
        keys = StoredAPIKeys(rows)
        if dev_key := os.environ.get("F1_DEV_API_KEY"):
            key = APIKey(
                key_id="fixture",
                user_id="alice",
                tenant_id="acme",
                created_at=time.time(),
            )
            rows.add(key, digest(dev_key))
        auth = Authenticator(oidc=OIDCVerifier(issuer.config), keys=keys)
        factory = app_factory or create_app
        app = factory(harness, auth=auth, client_tool_clock=FakeClock(folder / "clock"))
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            (folder / "oidc.json").write_text(
                json.dumps(
                    {
                        "issuer": issuer.issuer,
                        "audience": issuer.audience,
                        "harnessUrl": f"http://127.0.0.1:{port}",
                    }
                )
            )
            config = uvicorn.Config(app, log_level="warning", proxy_headers=False)
            uvicorn.Server(config).run(sockets=[listener])
    finally:
        harness.close()
        issuer.close()


if __name__ == "__main__":
    main(sys.argv[1:])
