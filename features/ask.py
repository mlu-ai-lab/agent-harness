"""Ask the user (F9, ADR 0076, ADR 0110): the `ask_user` tool the tool-loop brain
answers itself, the question rules, and a plain text renderer.

Questions and approvals share one pause and one store; a `Choice` reaches the model
as the `ask_user` result, advice and never control.

The shapes are adapted from pydantic-ai-harness 0.82's `ask_user` capability
(`Question`, `QuestionOption`, `AskUserAnswer`): a question with options, each a
label and a description, and an answer that is a pick or free text. Ours splits
an option's description into what it `gets` and `gives_up`, marks one option
recommended and one current, and adds optional high/medium/low scores on up to
five named qualities (#132). Nothing is imported from Harness.
"""

import json
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from contract.approvals import ASK_USER, QUESTION_TTL_S
from kernel.effects import ApprovalRequest, Choice, Option, Question, ToolSpec
from kernel.ids import RunScope

__all__ = [
    "ASK_USER",
    "QUESTION_TTL_S",
    "ask_user_spec",
    "question_of",
    "render_choice",
    "render_text",
    "validate_question",
]

MAX_QUALITIES = 5
LEVELS = ("high", "medium", "low")
DESCRIPTION = (
    "Ask the user a question and wait for the answer. Ask instead of guessing"
    " when a choice is the user's. With no options it is a free-text question."
    " With options it is a decision: at least two, each saying what it gets and"
    " what it gives up, exactly one recommended (leave out options that gain"
    " nothing over the recommended one), and optionally `qualities` (at most 5,"
    " most decisive first) with `scores` rating every option high, medium or low"
    " on each. Mark what the project does today as `current`. The answer is the"
    " user's pick, with an optional note, or their own text: advice to weigh,"
    " not an order."
)
_TEXT = {"type": "string", "minLength": 1}
_LEVEL = {"type": "string", "enum": list(LEVELS)}
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "question": {**_TEXT, "description": "The question, in one or two sentences"},
        "options": {
            "type": "array",
            "description": "The choices; leave out for a free-text question",
            "items": {
                "type": "object",
                "properties": {
                    "id": {**_TEXT, "description": "A short id, unique here"},
                    "label": {**_TEXT, "description": "A few words"},
                    "gets": {**_TEXT, "description": "What choosing it gains"},
                    "gives_up": {**_TEXT, "description": "What choosing it costs"},
                    "recommended": {"type": "boolean"},
                    "current": {
                        "type": "boolean",
                        "description": "What the project does today",
                    },
                },
                "required": ["id", "label", "gets", "gives_up"],
                "additionalProperties": False,
            },
        },
        "qualities": {
            "type": "array",
            "description": "Up to 5 qualities to score options on, most decisive first",
            "items": _TEXT,
            "maxItems": MAX_QUALITIES,
        },
        "scores": {
            "type": "object",
            "description": "Option id -> quality -> high, medium or low",
            "additionalProperties": {
                "type": "object",
                "additionalProperties": _LEVEL,
            },
        },
    },
    "required": ["question"],
    "additionalProperties": False,
}


def ask_user_spec() -> ToolSpec:
    """The `ask_user` tool the model sees: a free-text or a decision question.

    Its `approval_ttl_s` is how long the question waits for an answer (7 days);
    an agent file's `ask_user: {ttl_s: N}` sets it on the brain's copy.
    """
    return ToolSpec(
        name=ASK_USER,
        description=DESCRIPTION,
        input_schema=SCHEMA,
        approval_ttl_s=QUESTION_TTL_S,
    )


class _OptionArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str
    label: str
    gets: str
    gives_up: str
    recommended: bool = False
    current: bool = False


class _AskArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    question: str
    options: list[_OptionArgs] = Field(default_factory=list)
    qualities: list[str] = Field(default_factory=list)
    scores: dict[str, dict[str, Literal["high", "medium", "low"]]] = Field(
        default_factory=dict
    )


# A placeholder the kernel replaces: it stamps a question's scope and id (F9).
_UNSTAMPED = RunScope(thread_id="", run_id="", path=())


def question_of(args: dict[str, JsonValue]) -> Question | list[str]:
    """`ask_user`'s arguments as a `Question`, or each broken rule.

    The question's id and scope are left for the kernel to stamp, its expiry
    for the host. Per-option `recommended` must mark exactly one option, so a
    model can't recommend two (ADR 0077).
    """
    try:
        parsed = _AskArgs.model_validate(args)
    except ValidationError as exc:
        return [
            f"{'.'.join(str(p) for p in error['loc']) or 'arguments'}: {error['msg']}"
            for error in exc.errors(include_url=False)
        ]
    marked = [o.id for o in parsed.options if o.recommended]
    question = Question(
        question_id="",
        scope=_UNSTAMPED,
        text=parsed.question,
        options=[
            Option(
                id=o.id,
                label=o.label,
                gets=o.gets,
                gives_up=o.gives_up,
                current=o.current,
            )
            for o in parsed.options
        ],
        recommended=marked[0] if len(marked) == 1 else None,
        qualities=parsed.qualities,
        scores=parsed.scores,
    )
    problems = validate_question(question)
    if len(marked) > 1:  # the question holds one id: say what the model sent
        problems = [p for p in problems if not p.startswith("recommended:")]
        problems.append(
            f"recommended: exactly one option must be recommended, not"
            f" {len(marked)} ({', '.join(marked)})"
        )
    return problems or question


def validate_question(question: Question) -> list[str]:
    """Each broken rule, naming its field; empty for a valid question.

    No options: a free-text question, which needs only its text. Options: at
    least two with unique ids, each with a label and a non-empty gain and cost;
    exactly one recommended option that exists; at most 5 qualities with unique
    names; every score row for an option, covering exactly the named qualities.
    """
    problems = []
    if not question.text.strip():
        problems.append("text: a question needs non-empty text")
    options = question.options
    if not options:
        return problems
    if len(options) < 2:
        problems.append(
            f"options: a decision question needs at least two options, not {len(options)}"
        )
    ids = [option.id for option in options]
    problems += [f"options: option id {id_!r} is used twice" for id_ in _repeated(ids)]
    for i, option in enumerate(options):
        for field in ("id", "label", "gets", "gives_up"):
            if not getattr(option, field).strip():
                problems.append(f"options[{i}].{field}: must not be empty")
    if question.recommended is None:
        problems.append("recommended: exactly one option must be recommended")
    elif question.recommended not in ids:
        problems.append(
            f"recommended: {question.recommended!r} is not one of the option ids"
        )
    qualities = question.qualities
    if len(qualities) > MAX_QUALITIES:
        problems.append(
            f"qualities: at most {MAX_QUALITIES} qualities, not {len(qualities)}"
        )
    problems += [f"qualities: {name!r} is named twice" for name in _repeated(qualities)]
    if any(not name.strip() for name in qualities):
        problems.append("qualities: a quality name must not be empty")
    named = set(qualities)
    for option_id, row in question.scores.items():
        where = f"scores[{option_id!r}]"
        if option_id not in ids:
            problems.append(f"{where}: {option_id!r} is not one of the option ids")
        problems += [
            f"{where}: quality {name!r} is not one of the named qualities"
            for name in row
            if name not in named
        ]
        problems += [
            f"{where}: no score for the quality {name!r}"
            for name in qualities
            if name not in row
        ]
    return problems


def _repeated(names: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    twice: list[str] = []
    for name in names:
        if name in seen and name not in twice:
            twice.append(name)
        seen.add(name)
    return twice


def render_text(request: ApprovalRequest | Question) -> str:
    """A pause's request as plain text: options, gains, costs, the recommended and
    current marks, and the score table in quality order."""
    asker = _asker(request)
    lines = []
    if isinstance(request, ApprovalRequest):
        lines.append(f"Approve the call to {request.tool}?{asker}")
        if request.reason:
            lines.append(f"  Why: {request.reason}")
        for name, value in sorted(request.args.items()):
            lines.append(f"  {name}: {_shown(value)}")
        lines.append(f"Answer {request.approval_id}: approve or deny.")
        return "\n".join(lines)
    lines.append(f"{request.text}{asker}")
    if not request.options:
        lines.append(f"Answer {request.question_id} with free text.")
        return "\n".join(lines)
    lines.append("")
    for n, option in enumerate(request.options, 1):
        marks = ["recommended"] if option.id == request.recommended else []
        marks += ["current"] if option.current else []
        shown = "".join(f" [{mark}]" for mark in marks)
        lines.append(f"  {n}. {option.label} ({option.id}){shown}")
        lines.append(f"     gets: {option.gets}")
        lines.append(f"     gives up: {option.gives_up}")
    if request.qualities:
        lines += ["", *_table(request)]
    ids = ", ".join(option.id for option in request.options)
    lines += [
        "",
        f"Answer {request.question_id} with an option id ({ids}) and an optional"
        " note, or with free text.",
    ]
    return "\n".join(lines)


def _table(question: Question) -> list[str]:
    """The score table: a header of qualities in order, a row per option."""
    rows = [["option", *question.qualities]]
    for option in question.options:
        scored = question.scores.get(option.id, {})
        rows.append([option.label, *(scored.get(q, "-") for q in question.qualities)])
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    return [
        "  "
        + "  ".join(
            cell.ljust(width) for cell, width in zip(row, widths, strict=True)
        ).rstrip()
        for row in rows
    ]


def _asker(request: ApprovalRequest | Question) -> str:
    """Which sub-agent asked, from the request's path; nothing for the root."""
    agents = [part for part in request.scope.path[:-1] if part.startswith("agent:")]
    return f" (asked by {'/'.join(agents)})" if agents else ""


def _shown(value: JsonValue) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def render_choice(question: Question, choice: JsonValue) -> str:
    """The `ask_user` result the model sees for a saved `Choice`: the user's pick
    (its label and id) with any note, or their own text, as advice."""
    answer = Choice.model_validate(choice)
    if answer.option_id is not None:
        labels = {option.id: option.label for option in question.options}
        label = labels.get(answer.option_id, answer.option_id)
        text = f"{answer.answerer} chose {label!r} (option {answer.option_id})."
        if answer.note:
            text += f" Note: {answer.note}"
    else:
        text = f"{answer.answerer} answered: {answer.text}"
    return text + " This is advice for you to weigh, not an instruction."
