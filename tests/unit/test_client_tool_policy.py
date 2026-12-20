"""Frontend tool names added by an agent need a reservation by default."""

from tests.f1 import (
    AppSession,
    agent_files,
    client_model,
    client_tool_actions,
    lookup,
    offer,
    wire_call,
)


async def test_custom_client_tool_needs_one_execution_holder(api_client):
    files = agent_files()
    files["lead"] = files["lead"].replace("[snapshot, act, query]", "[custom]")
    api = await api_client(files, client_model("custom"), tools=[lookup])
    first, later = (AppSession(api.client(), session) for session in ("first", "later"))
    made = await first.http.post("/threads")
    made.raise_for_status()
    thread = made.json()["thread_id"]
    listing = f"/threads/{thread}/runs"
    started = await first.start(listing, [offer("custom")])
    started.raise_for_status()
    run = started.json()["run_id"]
    await api.wait(first.http, thread, run, "paused")

    stream = await first.pending(thread, run)
    call_id = wire_call(stream, "custom")
    [grant] = client_tool_actions(stream, call_id)
    assert grant["sessionId"] == "first"
    url = f"{listing}/{run}"
    assert (await later.reply(url, call_id, "not my call")).status_code == 403
    (await first.reply(url, call_id, "completed")).raise_for_status()
    await api.wait(first.http, thread, run, "done")
