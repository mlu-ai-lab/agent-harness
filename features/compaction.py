"""The compaction block (F4, ADR 0072, ADR 0107): trims as a pure `model_view` step,
and summaries as saved model steps the tool-loop brain emits. Both off by default.

`CompactionExtension` runs the agent file's trims on every model call's messages
(Harness's, passed in as `trim`: features never import ports) and turns a failed
summary call into an empty reply, so the brain falls back to clearing old tool
results instead of the run failing. The rest of this module is the summary
strategy the brain uses: pure functions over `Msg` and the prompt text.

Vendored in part, adapted to our `Msg` (the #162 bake-off picked Pi's prompt):
- From Pi (https://github.com/badlogic/pi-mono, @earendil-works/pi coding-agent
  1.10.0), MIT, Copyright (c) 2026 Earendil Inc.:
  packages/coding-agent/src/core/compaction/compaction.ts at e73029b (the chars/4
  token estimate, the cut point that keeps the last `keep_tokens` verbatim, the
  summary and update prompts), compaction/utils.ts at 9e870f6 (the system
  prompt, the conversation serialised as text, the cumulative read and modified
  file lists) and core/messages.ts at e73029b (the summary's framing).
- From Codex (https://github.com/openai/codex at 5d11340, after rust-v0.179.0),
  codex-rs/core/src/compact.rs, Apache-2.0, Copyright OpenAI: the rule that
  keeps the user's own messages verbatim, newest first, up to 20,000 tokens
  (COMPACT_USER_MESSAGE_MAX_TOKENS). No Codex text is copied.
See vendor.toml and THIRD_PARTY_NOTICES.
"""

import json
from collections.abc import Callable, Sequence
from decimal import Decimal
from math import ceil
from typing import Literal

from pydantic import BaseModel, Field, JsonValue

from contract.messages import (
    DocumentPart,
    ImagePart,
    Msg,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolResultPart,
)
from kernel.effects import ModelFailure, ToolSpec, Usage
from kernel.pipeline import Stage
from kernel.ports import ModelPort, ModelRequest, ModelResult

type Trim = Literal[
    "clear_tool_results", "deduplicate_file_reads", "clamp_oversized_messages"
]
type View = Callable[[list[Msg]], list[Msg]]

SUMMARY = "summary:"  # a summary step's effect id is summary:<n> (ADR 0077)


def summary_id(n: int) -> str:
    return f"{SUMMARY}{n}"


def is_summary(effect_id: str) -> bool:
    return effect_id.startswith(SUMMARY)


# ---- Prompts (Pi, MIT): the bake-off's pick (#162), kept apart from the logic

# Pi's SUMMARIZATION_SYSTEM_PROMPT, verbatim.
SUMMARY_SYSTEM = """You are a context summarization assistant. Your task is to read a conversation between a user and an AI assistant, then produce a structured summary following the exact format specified.

Do NOT continue the conversation. Do NOT respond to any questions in the conversation. ONLY output the structured summary."""

# Where the conversation is. Pi's prompts say "The messages above are"; ours come
# before the conversation, which ends with its newest message on its own.
_WHERE = "The conversation in <conversation> tags, and the newest message after it, are"

# Pi's SUMMARIZATION_PROMPT.
SUMMARY_PROMPT = f"""{_WHERE} a conversation to summarize. Create a structured context checkpoint summary that another LLM will use to continue the work.

Use this EXACT format:

## Goal
[What is the user trying to accomplish? Can be multiple items if the session covers different tasks.]

## Constraints & Preferences
- [Any constraints, preferences, or requirements mentioned by user]
- [Or "(none)" if none were mentioned]

## Progress
### Done
- [x] [Completed tasks/changes]

### In Progress
- [ ] [Current work]

### Blocked
- [Issues preventing progress, if any]

## Key Decisions
- **[Decision]**: [Brief rationale]

## Next Steps
1. [Ordered list of what should happen next]

## Critical Context
- [Any data, examples, or references needed to continue]
- [Or "(none)" if not applicable]

Keep each section concise. Preserve exact file paths, function names, and error messages."""

# Pi's UPDATE_SUMMARIZATION_PROMPT: each summary is built on the previous one.
UPDATE_PROMPT = f"""{_WHERE} NEW conversation messages to incorporate into the existing summary provided in <previous-summary> tags.

Update the existing structured summary with new information. RULES:
- PRESERVE all existing information from the previous summary
- ADD new progress, decisions, and context from the new messages
- UPDATE the Progress section: move items from "In Progress" to "Done" when completed
- UPDATE "Next Steps" based on what was accomplished
- PRESERVE exact file paths, function names, and error messages
- If something is no longer relevant, you may remove it

Use this EXACT format:

## Goal
[Preserve existing goals, add new ones if the task expanded]

## Constraints & Preferences
- [Preserve existing, add new ones discovered]

## Progress
### Done
- [x] [Include previously done items AND newly completed items]

### In Progress
- [ ] [Current work - update based on progress]

### Blocked
- [Current blockers - remove if resolved]

## Key Decisions
- **[Decision]**: [Brief rationale] (preserve all previous, add new)

## Next Steps
1. [Update based on current state]

## Critical Context
- [Preserve important context, add new if needed]

Keep each section concise. Preserve exact file paths, function names, and error messages."""

FOCUS_NOTE = "Additional focus: {focus}"  # Pi's customInstructions

# Pi's COMPACTION_SUMMARY_PREFIX and SUFFIX: what wraps the summary in the view.
SUMMARY_PREFIX = (
    "The conversation history before this point was compacted into the following"
    " summary:\n\n<summary>\n"
)
SUMMARY_SUFFIX = "\n</summary>"

TOOL_RESULT_MAX_CHARS = 2000  # Pi's: a result's head is enough to summarise it

CLEARED = "[tool result cleared]"  # Harness ClearToolResults' placeholder

COMPACT = "compact"
COMPACT_REPLY = (
    "Compaction scheduled: older history will be summarised before your next turn."
)
COMPACT_SPEC = ToolSpec(
    name=COMPACT,
    description=(
        "Compact the conversation history before your next turn, to free context"
        " for the work ahead. Call this when you have finished a phase of work,"
        " such as exploring a codebase, and the detail gathered so far is no"
        " longer needed verbatim. Older messages are summarised; the most recent"
        " ones and the user's own messages are kept. Do not call it in the middle"
        " of a sub-task whose details you still need."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "focus": {
                "type": "string",
                "description": "What must survive the compaction, for example"
                " the plan and the paths you will edit next.",
            }
        },
        "additionalProperties": False,
    },
)


# ---- The summary in the brain's state


class Summary(BaseModel):
    """The latest summary: a saved model step's text, standing for the transcript's
    messages before `upto`, and every file the summarised messages read or changed."""

    text: str
    upto: int
    read_files: list[str] = Field(default_factory=list)
    modified_files: list[str] = Field(default_factory=list)

    def message(self) -> Msg:
        """The summary as the model sees it: Pi's framing, its text, then Pi's
        cumulative file lists."""
        lists = [
            f"<{tag}>\n" + "\n".join(files) + f"\n</{tag}>"
            for tag, files in (
                ("read-files", self.read_files),
                ("modified-files", self.modified_files),
            )
            if files
        ]
        body = "\n\n".join([self.text, *lists])
        return Msg(
            role="user", parts=[TextPart(text=SUMMARY_PREFIX + body + SUMMARY_SUFFIX)]
        )


def summary_request(
    previous: Summary | None, messages: Sequence[Msg], focus: str | None
) -> list[Msg]:
    """A summary call's messages (Pi's shape): the instructions, the previous
    summary to build on, then `messages` serialised as text, so the model reads a
    conversation instead of continuing one, and the newest message's text on its
    own. Sent as messages ending in a tool result, a live model answered with
    nothing (12 of 12 in the #162 bake-off); this shape summarised every time."""
    instructions = [SUMMARY_SYSTEM, UPDATE_PROMPT if previous else SUMMARY_PROMPT]
    if focus:
        instructions.append(FOCUS_NOTE.format(focus=focus))
    if previous is not None:
        instructions.append(f"<previous-summary>\n{previous.text}\n</previous-summary>")
    *older, newest = messages
    conversation = f"<conversation>\n{serialise(older)}\n</conversation>"
    return [
        Msg(role="system", parts=[TextPart(text="\n\n".join(instructions))]),
        Msg(role="user", parts=[TextPart(text=conversation)]),
        Msg(role="user", parts=[TextPart(text=_text(newest) or serialise([newest]))]),
    ]


def _text(message: Msg) -> str:
    """A message's text, its tool results' text included."""
    parts = []
    for part in message.parts:
        parts += part.parts if isinstance(part, ToolResultPart) else [part]
    return "".join(p.text for p in parts if isinstance(p, TextPart))


def serialise(messages: Sequence[Msg]) -> str:
    """Pi's serializeConversation: each message as a labelled line, tool calls as
    `name(arg=value)`, each result cut to its first TOOL_RESULT_MAX_CHARS, and no
    thinking (a provider's summary of it, often not sent back anyway)."""
    lines = []
    for message in messages:
        text = "".join(p.text for p in message.parts if isinstance(p, TextPart))
        if message.role == "user" and text:
            lines.append(f"[User]: {text}")
        elif message.role == "assistant":
            calls = [
                f"{p.name}("
                + ", ".join(
                    f"{k}={json.dumps(v, ensure_ascii=False)}"
                    for k, v in p.args.items()
                )
                + ")"
                for p in message.parts
                if isinstance(p, ToolCallPart)
            ]
            if text:
                lines.append(f"[Assistant]: {text}")
            if calls:
                lines.append(f"[Assistant tool calls]: {'; '.join(calls)}")
        for part in message.parts:
            if isinstance(part, ToolResultPart):
                result = "".join(p.text for p in part.parts if isinstance(p, TextPart))
                if len(result) > TOOL_RESULT_MAX_CHARS:
                    more = len(result) - TOOL_RESULT_MAX_CHARS
                    result = (
                        result[:TOOL_RESULT_MAX_CHARS]
                        + f"\n\n[... {more} more characters truncated]"
                    )
                if result:
                    lines.append(f"[Tool result]: {result}")
    return "\n\n".join(lines)


# The tools whose `path` argument a summary tracks (Pi's read, write and edit,
# by Harness FileSystem's names).
READS = frozenset({"read_file"})
WRITES = frozenset({"write_file", "edit_file"})


def tracked(
    previous: Summary | None, messages: Sequence[Msg]
) -> tuple[list[str], list[str]]:
    """The read-only and the modified files of `previous` and of the calls in
    `messages`, each sorted: a file once modified is listed as modified (Pi)."""
    read = set(previous.read_files) if previous else set()
    modified = set(previous.modified_files) if previous else set()
    for message in messages:
        for part in message.parts:
            if not isinstance(part, ToolCallPart):
                continue
            path = part.args.get("path")
            if not isinstance(path, str) or not path:
                continue
            if part.name in READS:
                read.add(path)
            elif part.name in WRITES:
                modified.add(path)
    return sorted(read - modified), sorted(modified)


# ---- Pi's token estimate and cut point

IMAGE_CHARS = 4800  # Pi's ESTIMATED_IMAGE_CHARS, for documents too
USER_MESSAGE_MAX_TOKENS = 20_000  # Codex's COMPACT_USER_MESSAGE_MAX_TOKENS


def _chars(part: object) -> int:
    match part:
        case TextPart() | ThinkingPart():
            return len(part.text)
        case ImagePart() | DocumentPart():
            return IMAGE_CHARS
        case ToolCallPart():
            return len(part.name) + len(json.dumps(part.args, ensure_ascii=False))
        case ToolResultPart():
            return sum(_chars(p) for p in part.parts)
    return 0


def estimate_tokens(message: Msg) -> int:
    """Pi's estimate: characters / 4, rounded up (it overestimates)."""
    return ceil(sum(_chars(part) for part in message.parts) / 4)


def estimate_tool_tokens(tool: ToolSpec) -> int:
    """Estimate the model-facing tool name, description and JSON schema."""
    schema = json.dumps(tool.input_schema, ensure_ascii=False)
    return ceil((len(tool.name) + len(tool.description) + len(schema)) / 4)


def cut_point(messages: Sequence[Msg], start: int, keep_tokens: int) -> int:
    """The first message to keep verbatim of `messages[start:]`, so the kept ones
    hold about `keep_tokens` (Pi's findCutPoint): walk back from the newest until
    `keep_tokens` are reached, then cut at the nearest user or assistant message
    at or after that one, never at a tool result. `start` when nothing can go."""
    cuts = [i for i in range(start, len(messages)) if messages[i].role != "tool"]
    if not cuts:
        return start
    total = 0
    for i in reversed(range(start, len(messages))):
        tokens = estimate_tokens(messages[i])
        if not tokens:
            continue
        total += tokens
        if total >= keep_tokens:
            return next((c for c in cuts if c >= i), cuts[-1])
    return cuts[0]


def last_turn(messages: Sequence[Msg], start: int) -> int:
    """The last cut point of `messages[start:]`: what a `compact` call keeps when
    every message fits in `keep_tokens`."""
    cuts = [i for i in range(start, len(messages)) if messages[i].role != "tool"]
    return cuts[-1] if cuts else start


def user_messages(messages: Sequence[Msg], brain_texts: frozenset[str]) -> list[Msg]:
    """The user's own messages in `messages`, verbatim, newest first up to
    `USER_MESSAGE_MAX_TOKENS` and back in order (Codex). A message over what is
    left keeps its head. Messages the brain wrote itself (`brain_texts`) aren't
    the user's."""
    own = [
        m
        for m in messages
        if m.role == "user"
        and "".join(p.text for p in m.parts if isinstance(p, TextPart))
        not in brain_texts
    ]
    kept: list[Msg] = []
    left = USER_MESSAGE_MAX_TOKENS
    for message in reversed(own):
        if left <= 0:
            break
        tokens = estimate_tokens(message)
        if tokens > left:
            head = "".join(p.text for p in message.parts if isinstance(p, TextPart))
            message = Msg(role="user", parts=[TextPart(text=head[: left * 4])])
        kept.append(message)
        left -= tokens
    return kept[::-1]


def cleared(message: Msg) -> Msg:
    """`message` with each tool result's content replaced by `CLEARED`."""
    if message.role != "tool":
        return message
    parts = [
        p.model_copy(update={"parts": [TextPart(text=CLEARED)]})
        if isinstance(p, ToolResultPart)
        else p
        for p in message.parts
    ]
    return message.model_copy(update={"parts": parts})


# ---- The extension


class CompactionExtension:
    stage = Stage.TOOL
    provides = frozenset({"compaction"})

    def __init__(
        self,
        *,
        trims: Sequence[Trim] = (),
        threshold_tokens: int | None = None,
        compact_tool: bool = False,
        keep_tokens: int = 20000,
        trim: View | None = None,
    ):
        """`trim` is the pure step for `trims`: the Harness passes
        `ports.harness.harness_trims(trims)` (features never import ports). The
        summary settings are the brain's; the extension only answers a failed
        summary call."""
        if trims and trim is None:
            raise ValueError(
                "compaction trims need trim=ports.harness.harness_trims(trims)"
            )
        if threshold_tokens is not None and threshold_tokens < 1:
            raise ValueError("compaction: threshold_tokens must be >= 1")
        if keep_tokens < 1:
            raise ValueError("compaction: keep_tokens must be >= 1")
        self.trims = tuple(trims)
        self.threshold_tokens, self.compact_tool = threshold_tokens, compact_tool
        self.keep_tokens = keep_tokens
        self._trim = trim if trims else None

    def model_view(self, messages: list[JsonValue]) -> list[JsonValue]:
        """The trims applied to the messages a model call is sent (pure)."""
        if self._trim is None:
            return messages
        view = self._trim([Msg.model_validate(m) for m in messages])
        return [m.model_dump(mode="json") for m in view]

    def wrap_model(self, model: ModelPort) -> ModelPort:
        return _SummaryFallback(model)


class _SummaryFallback(ModelPort):
    """A summary call that fails answers with an empty reply, which the brain
    takes as no summary. Inside the model step, so the reply is saved and a
    replay serves it like any answer."""

    def __init__(self, model: ModelPort):
        self.model = model

    async def complete(self, request: ModelRequest) -> ModelResult:
        try:
            return await self.model.complete(request)
        except ModelFailure as failure:
            if not request.path or not is_summary(request.path[-1]):
                raise
            failed = {"summary_failed": failure.kind, "error": str(failure)}
            empty = Msg(role="assistant", parts=[], provider_raw=failed)
            # Priced at nothing, as a failed call is: a capped run goes on (K11).
            free = Usage(cost_usd=Decimal(0))
            return ModelResult(message=empty.model_dump(mode="json"), usage=free)
