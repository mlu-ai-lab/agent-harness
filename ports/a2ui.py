"""Questions and approvals as A2UI cards (F9, ADR 0110): the one module that
imports `a2ui` (G2), over `a2ui-agent-sdk`'s v0.9 builder and message models.

A request becomes one surface, named by its run and id, drawn with the basic
catalog only, so any A2UI v0.9 client renders it with no code of ours:

1. `createSurface` on the basic catalog;
2. `updateDataModel`: the request as data (`/request`, without its expiry,
   which the AG-UI interrupt carries) and the answer form's starting values
   (`/answer`), so a renderer can draw its own card from data;
3. `updateComponents`: the card. A question shows its text, each option with
   what it gets and gives up and its recommended and current marks, the score
   table in quality order, then a picker bound to `/answer/option_id`, a note,
   a free-text answer and an `answer` button. An approval shows the tool, its
   reason and each argument, with `approve` and `deny` buttons.

A button's action is an A2UI event (`answer`, `approve`, `deny`) whose resolved
context carries the request's id and answer fields. The run API accepts that
message on resume. Pure: the same request always gives the same messages.
"""

import json
from typing import Any

from pydantic import JsonValue

from contract.extras import extra_imports
from kernel.effects import ApprovalRequest, Option, Question

with extra_imports("ui"):
    from a2ui.builder.v0_9 import (
        Action,
        ActionEvent,
        Button,
        Card,
        ChoicePicker,
        ChoicePickerOption,
        Column,
        ComponentBuilderNode,
        DataBinding,
        Divider,
        Row,
        Text,
        TextField,
    )
    from a2ui.core.schema.v0_9 import (
        CreateSurface,
        CreateSurfaceMessage,
        UpdateComponents,
        UpdateComponentsMessage,
        UpdateDataModel,
        UpdateDataModelMessage,
    )
    from a2ui.core.schema.v0_9.client_to_server import (
        A2uiClientActionMessage as A2uiClientActionMessage,
    )

CATALOG = "https://a2ui.org/specification/v0_9/catalogs/basic/catalog.json"
MARKS = (("recommended", "Recommended"), ("current", "What we do today"))


def resume_fields(
    message: A2uiClientActionMessage, run_id: str
) -> tuple[str, dict[str, JsonValue]]:
    """Translate a rendered card action into the run API's answer fields."""
    action = message.action
    context = action.context
    if action.name == "answer":
        request_id = context.get("question_id")
        text = context.get("text")
        picked = context.get("option_id")
        if isinstance(picked, list):
            if len(picked) > 1 or any(not isinstance(item, str) for item in picked):
                raise ValueError("Select at most one option")
            picked = picked[0] if picked else None
        # The form may have its recommended option selected alongside free text.
        if isinstance(text, str) and text.strip():
            picked = None
        elif isinstance(text, str):
            text = None
        fields = {"option_id": picked, "text": text, "note": context.get("note")}
    elif action.name in ("approve", "deny"):
        request_id = context.get("approval_id")
        approved = action.name == "approve"
        if context.get("approved") is not approved:
            raise ValueError("Approval context must match the action")
        fields = {
            "approved": approved,
            "args_hash": context.get("args_hash"),
            "message": context.get("message"),
        }
    else:
        raise ValueError(f"Unknown A2UI resume action {action.name!r}")
    if not isinstance(request_id, str) or action.surface_id != f"{run_id}/{request_id}":
        raise ValueError("A2UI surface must match the run and request id")
    return request_id, fields


def to_a2ui(request: ApprovalRequest | Question) -> list[dict[str, JsonValue]]:
    """The A2UI messages that show `request` as a card: options, the recommended
    one and the scores for a question; the tool and arguments for an approval."""
    scope = request.scope
    if isinstance(request, Question):
        surface = f"{scope.run_id}/{request.question_id}"
        card, answer = _question(request), _question_answer(request)
    else:
        surface = f"{scope.run_id}/{request.approval_id}"
        card, answer = _approval(request), {"message": ""}
    # Without its expiry, which the AG-UI interrupt carries: the host stamps it
    # from its clock, and a card is the same on every host (R1).
    shown = request.model_dump(mode="json", exclude={"expires_at"})
    data = {"request": shown, "answer": answer}
    messages = [
        CreateSurfaceMessage(
            create_surface=CreateSurface(surface_id=surface, catalog_id=CATALOG)
        ),
        UpdateDataModelMessage(
            update_data_model=UpdateDataModel(surface_id=surface, path="/", value=data)
        ),
        UpdateComponentsMessage(
            update_components=UpdateComponents(
                surface_id=surface, components=card.flatten()
            )
        ),
    ]
    return [
        m.model_dump(mode="json", by_alias=True, exclude_none=True) for m in messages
    ]


def _question(question: Question) -> ComponentBuilderNode:
    parts: list[ComponentBuilderNode] = [
        Text(id="text", text=question.text, variant="h3")
    ]
    for i, option in enumerate(question.options):
        parts.append(_option(question, i, option))
    if question.qualities:
        parts.append(Divider(id="scores_divider"))
        parts.append(_scores(question))
    if question.options:
        parts.append(
            ChoicePicker(
                id="pick",
                label="Your choice",
                options=[
                    ChoicePickerOption(label=o.label, value=o.id)
                    for o in question.options
                ],
                value=DataBinding(path="/answer/option_id"),
            )
        )
        parts.append(TextField(id="note", label="Note", value=_bound("note")))
        free = "Something else"
    else:
        free = "Your answer"
    parts.append(
        TextField(id="free_text", label=free, value=_bound("text"), variant="longText")
    )
    answer: dict[str, Any] = {"question_id": question.question_id}
    answer |= {name: _bound(name) for name in ("option_id", "text", "note")}
    parts.append(_button("answer", "Answer", answer, primary=True))
    return Card(id="root", child=Column(id="body", children=parts))


def _option(question: Question, i: int, option: Option) -> ComponentBuilderNode:
    """One option's card, named by its position: an option id may be any text."""
    marks = {
        "recommended": option.id == question.recommended,
        "current": option.current,
    }
    title = option.label + "".join(
        f" ({label})" for mark, label in MARKS if marks[mark]
    )
    return Card(
        id=f"option_{i}",
        child=Column(
            id=f"option_{i}_body",
            children=[
                Text(id=f"option_{i}_label", text=title, variant="h4"),
                Text(id=f"option_{i}_gets", text=f"Gets: {option.gets}"),
                Text(id=f"option_{i}_gives_up", text=f"Gives up: {option.gives_up}"),
            ],
        ),
    )


def _scores(question: Question) -> ComponentBuilderNode:
    """The trade-off table: a header of qualities, most decisive first, then
    one row per option with its level on each (blank where it has none)."""
    header = Row(
        id="scores_header",
        children=[
            Text(id="scores_header_option", text="Option", variant="caption"),
            *(
                Text(id=f"scores_header_{i}", text=quality, variant="caption")
                for i, quality in enumerate(question.qualities)
            ),
        ],
    )
    rows = [
        Row(
            id=f"scores_{n}",
            children=[
                Text(id=f"scores_{n}_option", text=option.label),
                *(
                    Text(
                        id=f"scores_{n}_{i}",
                        text=question.scores.get(option.id, {}).get(quality, ""),
                    )
                    for i, quality in enumerate(question.qualities)
                ),
            ],
        )
        for n, option in enumerate(question.options)
    ]
    return Column(id="scores", children=[header, *rows])


def _question_answer(question: Question) -> dict[str, Any]:
    """The answer form's starting values: the recommended option picked."""
    picked = [question.recommended] if question.recommended else []
    return {"option_id": picked, "text": "", "note": ""}


def _approval(request: ApprovalRequest) -> ComponentBuilderNode:
    parts: list[ComponentBuilderNode] = [
        Text(id="text", text=f"Approve {request.tool}?", variant="h3")
    ]
    if request.reason:
        parts.append(Text(id="reason", text=request.reason, variant="caption"))
    for i, (name, value) in enumerate(sorted(request.args.items())):
        shown = (
            value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        )
        parts.append(Text(id=f"arg_{i}", text=f"{name}: {shown}"))
    parts.append(TextField(id="message", label="Message", value=_bound("message")))
    common = {
        "approval_id": request.approval_id,
        "args_hash": request.args_hash,
        "message": _bound("message"),
    }
    buttons = [
        _button("approve", "Approve", {**common, "approved": True}, primary=True),
        _button("deny", "Deny", {**common, "approved": False}),
    ]
    parts.append(Row(id="buttons", children=buttons))
    return Card(id="root", child=Column(id="body", children=parts))


def _bound(name: str) -> DataBinding:
    return DataBinding(path=f"/answer/{name}")


def _button(
    name: str, label: str, context: dict, *, primary: bool = False
) -> ComponentBuilderNode:
    return Button(
        id=name,
        child=Text(id=f"{name}_label", text=label),
        variant="primary" if primary else "default",
        action=Action(event=ActionEvent(name=name, context=context)),
    )
