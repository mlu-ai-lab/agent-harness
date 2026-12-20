"""Authenticated AG-UI offers, execution reservations and result delivery."""

import asyncio
import json
import logging
import re
from collections.abc import Callable
from hashlib import sha256
from urllib.parse import unquote

from pydantic import JsonValue

from contract.client_tools import ClientTool, with_client_tools
from contract.fence import ThreadBusy
from contract.run_input import RunTask
from kernel.agent import reserved_names
from kernel.effects import Choice
from ports.agui import Tool, frontend_tool_offers, frontend_tool_results, tool_call_id
from ports.jsonschema import JsonSchemaValidator
from runtimes.langgraph import LangGraphHost
from server.auth import Caller
from server.runs import Conflict, Forbidden, Invalid, RunError, Runs

logger = logging.getLogger(__name__)


class ClientToolsPendingImplementation(NotImplementedError):
    """Kept for test processes from the F1 acceptance fixtures."""


def _declarations(raw: list[dict[str, JsonValue]]) -> dict[str, Tool]:
    tools = {}
    try:
        for offered in frontend_tool_offers(raw):
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", offered.name):
                raise ValueError("invalid frontend tool name")
            if offered.name in tools:
                raise ValueError(f"duplicate frontend tool {offered.name!r}")
            schema = offered.parameters
            if not isinstance(schema, dict) or schema.get("type") != "object":
                raise ValueError("frontend tool parameters need an object schema")
            # Tool argument validation may resolve references. Accept only local
            # standalone schemas so an app cannot make validation perform I/O.
            _local_schema(schema)
            JsonSchemaValidator().compile_local(schema)
            tools[offered.name] = offered
    except Exception as error:
        raise Invalid("Invalid frontend tool declaration") from error
    return tools


def _local_schema(value: JsonValue) -> None:
    if isinstance(value, dict):
        for key, member in value.items():
            if key in {"$id", "$schema", "$ref", "$dynamicRef", "$recursiveRef"}:
                raise ValueError("frontend tool schemas must be self-contained")
            _local_schema(member)
    elif isinstance(value, list):
        for item in value:
            _local_schema(item)


class ClientTools:
    def __init__(self, runs: Runs, clock: Callable[[], float]):
        self.runs = runs
        host = runs.harness.host
        self.host = host if isinstance(host, LangGraphHost) else None
        if self.host is not None:
            self.host.client_tool_clock = clock
        self.clock = clock

    def admit(
        self,
        agent: str,
        task: RunTask,
        raw: list[dict[str, JsonValue]],
        session: str | None,
    ) -> RunTask:
        configured = self.runs.harness.registry.agents.get(agent)
        if configured is None:
            raise Invalid(f"no agent {agent!r}")
        allowed, wait, approval = self.runs.harness.client_tool_policy(agent)
        offers = _declarations(raw)
        if reserved_names(configured.brain) & offers.keys():
            raise Invalid("frontend tool name collides with a server tool")
        pinned = [
            ClientTool(
                name=name,
                description=offer.description,
                input_schema=offer.parameters or {},
                risk="write" if name == "act" else "read",
                requires_approval=name == "act" and approval,
                # Re-entering the wait is safe. Its separate grant can only be
                # reserved once, even if the normal tool step replays.
                idempotent=name == "act",
                wait_s=wait,
            )
            for name, offer in offers.items()
            if name in allowed
        ]
        if pinned and self.host is None:
            raise Invalid("Frontend tools require a durable host")
        return with_client_tools(
            task, pinned, _session_key(session) if session else None
        )

    @staticmethod
    def compatible(header: str | None) -> Callable[[ClientTool], bool]:
        if header is None:
            # A direct AG-UI client can opt into the definitions pinned by
            # this run by sending its session header without an offer override.
            return lambda tool: True
        try:
            supplied = _declarations(json.loads(unquote(header)))
        except (ValueError, TypeError, Invalid) as error:
            raise Invalid("Invalid frontend tool offers") from error

        def matches(tool: ClientTool) -> bool:
            offer = supplied.get(tool.name)
            return offer is not None and tool.input_schema == offer.parameters

        return matches

    async def reserve(
        self,
        caller: Caller,
        thread: str,
        run: str,
        session: str,
        public: str | None,
        compatible: Callable[[ClientTool], bool],
    ) -> None:
        if self.host is None:
            return
        session_key = _session_key(session)
        # Anonymous transport labels cannot impersonate a browser's public
        # digest identifier, even within the same authenticated principal.
        public_id = "sha256:" + session_key
        if public is None and not session.startswith("sha256:"):
            public_id = session
        elif public is not None and public != public_id:
            return
        context, _, calls, starter = await self.host.client_pause(thread, run)
        if (context.tenant_id, context.user_id) != (caller.tenant_id, caller.user_id):
            return
        acts = [call for call in calls if call.client_call.name == "act"]
        if not acts:
            return
        if (
            starter is not None
            and starter != session_key
            and any(self.host.client_holder(call) is None for call in acts)
        ):
            # The starting page may have supplied local component state.
            # Give its stream one poll interval before a second page claims
            # a new act. The other page can still take over an ungranted call.
            remaining = min(call.deadline for call in acts) - self.clock()
            await asyncio.sleep(max(0, min(1, remaining / 2)))
        try:
            await self.host.reserve_client_calls(
                thread,
                run,
                principal=(caller.tenant_id, caller.user_id),
                session=session_key,
                public_session=public_id,
                compatible=compatible,
            )
        except ThreadBusy:
            # Another segment or reservation holds the fence. The app can
            # reconnect from its existing outbox cursor.
            return

    async def resume(
        self,
        caller: Caller,
        thread: str,
        run: str,
        raw: list[dict[str, JsonValue]],
        session: str | None,
        offers: str | None,
    ) -> dict[str, JsonValue]:
        try:
            messages = frontend_tool_results(raw)
        except ValueError as error:
            raise Invalid("Invalid frontend tool result message") from error
        if not messages or not session:
            raise Invalid("A client session and tool results are required")
        if self.host is None:
            raise Conflict("No frontend tools are waiting")
        pause, _ = await self.runs.require_paused(
            thread, run, tenant_id=caller.tenant_id
        )
        context, specs, calls, _ = await self.host.client_pause(thread, run)
        if (context.tenant_id, context.user_id) != (caller.tenant_id, caller.user_id):
            raise Forbidden("This app cannot answer this run")
        eligible = self.compatible(offers)
        names = {spec.name for spec in specs if eligible(spec)}
        by_id = {
            tool_call_id(run, call.scope.path, call.client_call.id): call
            for call in calls
        }
        answers: dict[str, Choice] = {}
        for message in messages:
            call = by_id.get(message.tool_call_id)
            if call is None or call.question_id in answers:
                raise Invalid("Unknown or duplicate frontend tool call")
            name = call.client_call.name
            if name not in names or (
                name == "act" and self.host.client_holder(call) != _session_key(session)
            ):
                raise Forbidden("This app cannot answer this tool call")
            if call.deadline <= self.clock():
                raise Conflict("Frontend tool call expired")
            content = message.content
            if not isinstance(content, str):
                content = json.dumps(message.model_dump(mode="json")["content"])
            answers[call.question_id] = Choice(
                text=content, note=message.error, answerer=caller.user_id
            )
        return await self.runs.continue_pause(
            thread, run, answers, tenant_id=caller.tenant_id, expected=pause.seq
        )

    async def watch(self) -> None:
        """Resume expired calls even when all apps have disconnected."""
        if self.host is None:
            return
        while True:
            try:
                for thread, run, tenant in await asyncio.to_thread(
                    self.host.backend.inbox.due_clients, self.clock()
                ):
                    try:
                        _, _, calls, _ = await self.host.client_pause(thread, run)
                        answers = {
                            call.question_id: Choice(
                                option_id="expired", answerer="harness"
                            )
                            for call in calls
                            if call.deadline <= self.clock()
                        }
                        if answers:
                            await self.runs.continue_pause(
                                thread, run, answers, tenant_id=tenant
                            )
                    except RunError, ThreadBusy:
                        continue  # another reply, timeout or worker raced us
            except Exception:
                logger.exception("Could not expire frontend tool calls")
            await asyncio.sleep(0.2)


def _session_key(value: str) -> str:
    return sha256(value.encode()).hexdigest()
