"""F22 entry points, reserved for the durable client-tool implementation (#412)."""

from collections.abc import Callable

from pydantic import JsonValue

from server.auth import Caller


class ClientToolsPendingImplementation(NotImplementedError):
    """The F22 HTTP entry point is still a T0 stub."""


async def admit_client_tools(
    caller: Caller,
    thread_id: str,
    agent: str,
    tools: list[dict[str, JsonValue]],
    *,
    clock: Callable[[], float],
) -> None:
    raise ClientToolsPendingImplementation("client tool admission")


async def resume_client_tools(
    caller: Caller,
    thread_id: str,
    run_id: str,
    messages: list[dict[str, JsonValue]],
) -> dict[str, JsonValue]:
    raise ClientToolsPendingImplementation("client tool resume")
