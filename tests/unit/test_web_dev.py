"""Keep the local launcher's scripted approval journey available."""

from contract.messages import Msg, TextPart, ToolCallPart
from kernel.ports import ModelRequest
from scripts.web_dev import DemoModel


async def test_demo_report_requests_approval():
    task = Msg(role="user", parts=[TextPart(text="Publish the demo report")])
    result = await DemoModel().complete(
        ModelRequest(path=("llm:0",), messages=[task.model_dump(mode="json")])
    )

    calls = [
        part
        for part in Msg.model_validate(result.message).parts
        if isinstance(part, ToolCallPart)
    ]
    assert [call.name for call in calls] == ["publish_report"]
