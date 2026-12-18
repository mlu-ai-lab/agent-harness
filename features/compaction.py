"""The compaction block (F4, ADR 0072, ADR 0107): trims as a pure `model_view` step,
and summaries as saved model steps the tool-loop brain emits. Both off by default.

`CompactionExtension` runs the agent file's trims on every model call's messages
(Harness's, passed in as `trim`: features never import ports) and turns a failed
summary call into an empty reply, so the brain falls back to clearing old tool
results instead of the run failing. The rest of this module is the summary
strategy the brain uses: pure functions over `Msg` and the prompt text.

Vendored in part, adapted to our `Msg`:
- From Pi (https://github.com/badlogic/pi-mono, @earendil-works/pi coding-agent
  1.10.0), packages/coding-agent/src/core/compaction/compaction.ts at e73029b and
  utils.ts at 9e870f6, MIT, Copyright (c) 2026 Earendil Inc.: the chars/4 token
  estimate, the cut point that keeps the last `keep_tokens` verbatim, the
  structured summary prompts (first and update), and the cumulative read and
  modified file lists.
- From Codex (https://github.com/openai/codex at 5d11340, after rust-v0.179.0),
  codex-rs/prompts/templates/compact/prompt.md and summary_prefix.md and
  codex-rs/core/src/compact.rs, Apache-2.0, by OpenAI: the handoff
  framing, and the user's own messages kept verbatim, newest first, up to 20,000
  tokens (COMPACT_USER_MESSAGE_MAX_TOKENS).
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


# ---- Prompts: one place, so the bake-off's winner swaps in without logic changes

# Pi's SUMMARIZATION_SYSTEM_PROMPT and Codex's handoff framing (prompt.md). The
# conversation arrives as messages, not as Pi's serialised text, so the rule
# against continuing it carries the weight Pi's <conversation> tags did.
SUMMARY_PROMPT = """You are performing a CONTEXT CHECKPOINT COMPACTION. The messages after this one are a conversation between a user and an AI assistant that uses tools. Create a handoff summary for another LLM that will resume the task from it.

Do NOT continue the conversation. Do NOT answer any question in it, and do NOT call tools: you have none. ONLY output the structured summary.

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

# Pi's UPDATE_SUMMARIZATION_INSTRUCTIONS: each summary is built on the previous
# one. It names the start of SUMMARY_PREFIX: change both together.
UPDATE_PROMPT = """You are performing a CONTEXT CHECKPOINT COMPACTION. The messages after this one are a conversation between a user and an AI assistant that uses tools. One of them, starting "Another language model started to solve this problem", holds the summary made at the previous checkpoint. Update that summary into a handoff summary for another LLM that will resume the task from it.

Do NOT continue the conversation. Do NOT answer any question in it, and do NOT call tools: you have none. ONLY output the structured summary.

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

KEPT_NOTE = (
    "The user's own messages and the last {kept} messages stay verbatim after"
    " your summary; record what they rely on, but you need not repeat them."
)
FOCUS_NOTE = "Additional focus: {focus}"  # Pi's customInstructions

# Codex's summary_prefix.md: what heads the summary in the model view.
SUMMARY_PREFIX = (
    "Another language model started to solve this problem and produced a summary"
    " of its thinking process. You also have access to the state of the tools"
    " that were used by that language model. Use this to build on the work that"
    " has already been done and avoid duplicating work. Here is the summary"
    " produced by the other language model, use the information in this summary"
    " to assist with your own analysis:"
)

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


def summary_instructions(*, update: bool, kept: int, focus: str | None) -> str:
    """The summary call's system message: the prompt, what stays verbatim, and
    the `compact` call's focus, if it gave one."""
    prompt = UPDATE_PROMPT if update else SUMMARY_PROMPT
    notes = [KEPT_NOTE.format(kept=kept)]
    if focus:
        notes.append(FOCUS_NOTE.format(focus=focus))
    return "\n\n".join([prompt, *notes])


# ---- The summary in the brain's state


class Summary(BaseModel):
    """The latest summary: a saved model step's text, standing for the transcript's
    messages before `upto`, and every file the summarised messages read or changed."""

    text: str
    upto: int
    read_files: list[str] = Field(default_factory=list)
    modified_files: list[str] = Field(default_factory=list)

    def message(self) -> Msg:
        """The summary as the model sees it: Codex's prefix, then Pi's file lists."""
        lists = [
            f"<{tag}>\n" + "\n".join(files) + f"\n</{tag}>"
            for tag, files in (
                ("read-files", self.read_files),
                ("modified-files", self.modified_files),
            )
            if files
        ]
        body = "\n\n".join([f"{SUMMARY_PREFIX}\n{self.text}", *lists])
        return Msg(role="user", parts=[TextPart(text=body)])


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
