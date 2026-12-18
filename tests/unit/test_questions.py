"""#132 (F9, ADR 0110): questions in the one pause, beside approvals.

The kernel stamps a brain's question and asks it again under the next id when
it goes stale; the desk times it out, checks the answer and records it in the
approval store; the tool-loop brain turns `ask_user` calls into questions; the
outbox carries each one as an AG-UI interrupt and an A2UI card.
"""

import time

import pytest
from pydantic import BaseModel, JsonValue

from agents.agentfile import AskUser
from agents.harness import Harness
from agents.toolloop import ToolLoopBrain
from agents.tools import tool
from contract.approvals import (
    ASK_USER,
    QUESTION_TTL_S,
    ApprovalDesk,
    ApprovalsExtension,
    SavedChoice,
    question_hash,
)
from contract.runs import ChoiceAnswer, typed
from contract.sqlite import SQLiteApprovalStore
from features.ask import ask_user_spec, question_of, render_choice, render_text
from kernel.agent import build_registry, make_agent
from kernel.approval import choice_problem, request_hash, request_id
from kernel.brain import Pins
from kernel.context import RunContext
from kernel.effects import (
    ApprovalRequest,
    AskHuman,
    Choice,
    Decision,
    Done,
    Option,
    Question,
)
from kernel.ids import RunScope
from kernel.ports import Finished, Paused
from ports.a2ui import to_a2ui
from ports.agui import to_interrupt
from runtimes.plain import PlainHost
from tests.blocks import blocks_harness, reference_agent, reference_tools, requests_at
from tests.support import ScriptedModel, Tools, final, response, text

RUN = RunScope(thread_id="t", run_id="r", path=())
PICK = Question(
    question_id="",
    scope=RunScope(thread_id="", run_id="", path=()),
    text="Which store?",
    options=[
        Option(id="a", label="A", gets="fast", gives_up="small"),
        Option(id="b", label="B", gets="big", gives_up="slow"),
    ],
    recommended="a",
)


class Asked(BaseModel):
    v: int = 1
    got: JsonValue = None


class AskOnce:
    """A brain that asks `question` once, then answers with what it got back."""

    name, tools, delegates, skills, upgrades = "asker", (), {}, (), {}
    model_tools: tuple = ()  # the tools only its model sees; ask_user sets a TTL
    State = Asked

    def __init__(self, question: Question):
        self.question = question

    def start(self, task, pins):
        return self.State()

    def decide(self, state):
        if state.got is not None:
            return [Done(answer=state.got)]
        return [AskHuman(effect_id="tool:0.0", request=self.question)]

    def fold(self, state, effects, results):
        [result] = results
        assert result.effect_id == "tool:0.0"
        return state.model_copy(update={"got": result.model_dump(mode="json")})


class Answers:
    """A HumanPort that answers each round from a list, recording what it saw."""

    def __init__(self, *rounds):
        self.rounds, self.asked = list(rounds), []

    async def ask(self, requests):
        self.asked.append(list(requests))
        answer = self.rounds.pop(0)
        return {request_id(r): answer for r in requests}


async def run_plain(tmp_path, question, human, *, ttl_s=None):
    brain = AskOnce(question)
    if ttl_s is not None:  # the desk reads a question's TTL from ask_user's spec
        spec = ask_user_spec().model_copy(update={"approval_ttl_s": ttl_s})
        brain.model_tools = (spec,)
    store = SQLiteApprovalStore(tmp_path / "a.sqlite")
    agent = make_agent(brain, extensions=[ApprovalsExtension(store)])
    host = PlainHost(
        build_registry([agent]), model=ScriptedModel({}), tools=Tools(), human=human
    )
    status = await host.start("t", "asker", "go")
    return status, store


async def test_the_kernel_stamps_a_brains_question_and_returns_the_choice(tmp_path):
    human = Answers(Choice(option_id="b", note="room to grow", answerer="Mi"))
    status, store = await run_plain(tmp_path, PICK, human)
    assert isinstance(status, Finished)
    [[asked]] = human.asked
    assert asked.question_id == "tool:0.0/ask:0" and asked.scope.path == ("tool:0.0",)
    assert asked.scope.run_id == status.run_id  # the kernel's scope, not the brain's
    assert asked.expires_at is not None
    assert asked.expires_at == pytest.approx(time.time() + QUESTION_TTL_S, abs=60)
    got = status.result.answer
    assert got["value"]["option_id"] == "b" and got["value"]["note"] == "room to grow"
    saved = store.get(asked.scope)
    assert isinstance(saved, SavedChoice)
    assert saved.question_hash == question_hash(asked)
    assert saved.choice.option_id == "b"


async def test_an_answer_that_is_not_one_of_its_options_is_asked_again(tmp_path):
    pick = {
        "question": "Which store?",
        "options": [
            {"id": "a", "label": "A", "gets": "fast", "gives_up": "small"},
            {"id": "b", "label": "B", "gets": "big", "gives_up": "slow"},
        ],
    }
    pick["options"][0]["recommended"] = True
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("c0", ASK_USER, pick)]),
            ("llm:1",): final("stored"),
        }
    )
    h = blocks_harness(tmp_path, lead(), model)
    paused = await h.run("lead", "Go.", thread="t")
    [asked] = paused.requests
    for wrong in (
        Choice(option_id="c", answerer="Mi"),  # not one of its options
        Decision(approved=True, args_hash="h", approver="Mi"),  # not a Choice
        {"text": 3, "answerer": "Mi"},  # not typed
    ):
        paused = await h.resume(paused, {asked.question_id: wrong})
        assert isinstance(paused, Paused) and paused.requests == [asked]  # same id
    other = Choice(text="neither, use C", answerer="Mi")  # free text: something else
    done = await h.resume(paused, {asked.question_id: other})
    assert isinstance(done, Finished)
    assert "neither, use C" in text(requests_at(model, ("llm:1",))[0].messages[-1])


async def test_an_expired_question_is_asked_again_under_the_next_id(tmp_path):
    class Slow(Answers):
        async def ask(self, requests):
            if not self.asked:
                time.sleep(1.2)  # past the 1 s TTL: the first answer is stale
            return await super().ask(requests)

    slow = Slow(
        Choice(text="too late", answerer="Mi"),
        Choice(text="late but fresh", answerer="Mi"),
    )
    status, store = await run_plain(tmp_path, PICK, slow, ttl_s=1)
    assert isinstance(status, Finished)
    first, second = (round_[0] for round_ in slow.asked)
    assert first.question_id == "tool:0.0/ask:0"
    assert second.question_id == "tool:0.0/ask:1"
    assert second.expires_at > first.expires_at
    assert status.result.answer["value"]["text"] == "late but fresh"
    assert store.get(second.scope).choice.text == "late but fresh"


def test_a_saved_choice_answers_the_same_question_even_after_expiry(tmp_path):
    store = SQLiteApprovalStore(tmp_path / "a.sqlite")
    desk = ApprovalDesk(store)
    scope = RUN.model_copy(update={"path": ("tool:0.0",)})
    asked = PICK.model_copy(update={"scope": scope, "question_id": "tool:0.0/ask:0"})
    effect = desk.stamp(AskHuman(effect_id="tool:0.0/ask:0", request=asked), 100.0)
    assert effect.request.expires_at == 100.0 + QUESTION_TTL_S
    pick = Choice(option_id="a", answerer="Mi")
    assert desk.settle(effect, None, 101.0) is None  # still open
    answered = desk.settle(effect, pick.model_dump(), 101.0)
    assert answered is not None and answered.value == pick.model_dump(mode="json")
    late = 100.0 + QUESTION_TTL_S + 1
    again = desk.settle(effect, None, late)  # after expiry: the saved answer holds
    assert again is not None and again.error_kind is None
    other = effect.model_copy(
        update={"request": effect.request.model_copy(update={"text": "Another?"})}
    )
    stale = desk.settle(other, None, late)  # a changed question at the same scope
    assert stale is not None and stale.error_kind == "retryable"


def test_the_approval_store_keeps_decisions_and_choices_apart(tmp_path):
    store = SQLiteApprovalStore(tmp_path / "a.sqlite")
    gated = RUN.model_copy(update={"path": ("tool:0.1",)})
    asking = RUN.model_copy(update={"path": ("tool:0.0",)})
    decision = Decision(approved=False, args_hash="h", approver="Mi", message="no")
    saved = SavedChoice(
        question_hash="q", choice=Choice(text="Tuesday", note="n", answerer="Mi")
    )
    store.put(gated, decision)
    store.put(asking, saved)
    store.put(
        asking, SavedChoice(question_hash="q", choice=Choice(text="x", answerer="E"))
    )
    assert store.get(gated) == decision
    assert store.get(asking) == saved  # the first answer recorded is kept


def test_choice_problem_takes_one_option_or_free_text():
    assert choice_problem(PICK, Choice(option_id="a", note="ok", answerer="M")) is None
    assert choice_problem(PICK, Choice(text="neither", answerer="M")) is None
    assert choice_problem(PICK, Choice(option_id="z", answerer="M"))
    assert choice_problem(PICK, Choice(answerer="M"))
    assert choice_problem(PICK, Choice(text="  ", answerer="M"))
    assert choice_problem(PICK, Choice(option_id="a", text="and", answerer="M"))
    free = PICK.model_copy(update={"options": [], "recommended": None})
    assert choice_problem(free, Choice(option_id="a", answerer="M"))


def test_request_ids_and_hashes_read_both_kinds():
    approval = ApprovalRequest(
        approval_id="tool:0.1/ask:0",
        scope=RUN,
        target_call_id="c",
        tool="publish",
        args={},
        args_hash="h",
    )
    asked = PICK.model_copy(update={"question_id": "tool:0.0/ask:0"})
    assert (request_id(approval), request_hash(approval)) == ("tool:0.1/ask:0", "h")
    assert request_id(asked) == "tool:0.0/ask:0"
    stamped = asked.model_copy(update={"expires_at": 5.0, "question_id": "x"})
    assert request_hash(stamped) == question_hash(asked)  # id and expiry left out


def test_a_delivered_choice_is_typed_strictly():
    assert isinstance(typed({"text": "Tuesday", "answerer": "Mi"}), ChoiceAnswer)
    assert typed({"option_id": 3, "answerer": "Mi"}) is None  # not a string
    approved = typed({"approved": True, "args_hash": "h", "approver": "Mi"})
    assert isinstance(approved, Decision)


def test_ask_user_arguments_become_a_question_or_name_the_rule():
    question = question_of(
        {
            "question": "Which store?",
            "options": [
                {"id": "a", "label": "A", "gets": "fast", "gives_up": "small"},
                {
                    "id": "b",
                    "label": "B",
                    "gets": "big",
                    "gives_up": "slow",
                    "recommended": True,
                    "current": True,
                },
            ],
        }
    )
    assert isinstance(question, Question)
    assert question.recommended == "b" and question.options[1].current
    assert question_of({"question": "What name?"}) == Question(
        question_id="", scope=question.scope, text="What name?"
    )
    assert any("question" in p for p in question_of({}))
    assert any("extra" in p.lower() for p in question_of({"question": "q", "x": 1}))
    bad = question_of({"question": "q", "scores": {"a": {"speed": "fast"}}})
    assert isinstance(bad, list) and any("scores" in p for p in bad)


def test_the_tool_loop_offers_ask_user_only_when_on():
    off = ToolLoopBrain("a", "p", [])
    on = ToolLoopBrain("a", "p", [], ask_user=AskUser(ttl_s=60))
    plain = ToolLoopBrain("a", "p", [], ask_user=True)
    names = [t.name for t in off.decide(off.start("go", Pins()))[0].tools]
    assert ASK_USER not in names
    [call] = on.decide(on.start("go", Pins()))
    asked = next(t for t in call.tools if t.name == ASK_USER)
    assert asked.approval_ttl_s == 60
    assert call.tools[-1].name == "final_answer"
    assert next(t for t in plain.model_tools if t.name == ASK_USER).approval_ttl_s == (
        QUESTION_TTL_S
    )
    with pytest.raises(ValueError, match="ask_user"):
        ToolLoopBrain("a", "p", [ask_user_spec()], ask_user=True)


def lead(ask="true"):
    return {"lead": f"---\ndescription: Asks\nask_user: {ask}\n---\nYou ask.\n"}


async def test_a_malformed_question_goes_back_to_the_model_without_a_pause(tmp_path):
    two = {
        "question": "Which?",
        "options": [
            {"id": "a", "label": "A", "gets": "g", "gives_up": "", "recommended": True},
            {"id": "a", "label": "B", "gets": "g", "gives_up": "c"},
        ],
    }
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("c0", ASK_USER, two)]),
            ("llm:1",): final("gave up asking"),
        }
    )
    done = await blocks_harness(tmp_path, lead(), model).run("lead", "Go.", thread="t")
    assert isinstance(done, Finished)
    refused = text(requests_at(model, ("llm:1",))[0].messages[-1])
    assert refused.startswith("Error (invalid_args)")
    assert "used twice" in refused and "gives_up" in refused


async def test_without_ask_user_the_call_is_an_unknown_tool(tmp_path):
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("c0", ASK_USER, {"question": "Q?"})]),
            ("llm:1",): final("ok"),
        }
    )
    files = {"lead": "---\ndescription: Plain\n---\nYou answer.\n"}
    done = await blocks_harness(tmp_path, files, model).run("lead", "Go.", thread="t")
    assert isinstance(done, Finished)
    refused = text(requests_at(model, ("llm:1",))[0].messages[-1])
    assert "invalid_args" in refused and "Unknown tool" in refused


async def test_a_question_reaches_the_outbox_as_an_interrupt_and_a_card(tmp_path):
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("c0", ASK_USER, {"question": "Name?"})]),
            ("llm:1",): final("named"),
        }
    )
    h = blocks_harness(tmp_path, lead("{ttl_s: 600}"), model)
    paused = await h.run("lead", "Go.", thread="t")
    assert isinstance(paused, Paused)
    [question] = paused.requests
    assert isinstance(question, Question) and question.question_id == "tool:0.0/ask:0"
    events = h.outbox.read()
    [card] = [e for e in events if e.get("name") == "a2ui"]
    assert card["value"] == to_a2ui(question)
    [interrupt] = events[-1]["outcome"]["interrupts"]
    assert interrupt == to_interrupt(question)
    assert interrupt["reason"] == "question" and interrupt["message"] == "Name?"
    assert interrupt["expiresAt"] is not None
    names = [e.get("toolCallName") for e in events if e["type"] == "TOOL_CALL_START"]
    assert ASK_USER not in names  # a question is not a tool call a UI waits on
    again = await h.resume(paused, {})  # no answer: the same pause, no new card
    assert isinstance(again, Paused) and again.requests == paused.requests
    assert [e for e in h.outbox.read() if e.get("name") == "a2ui"] == [card]
    done = await h.resume(
        again, {question.question_id: Choice(text="Q4", answerer="M")}
    )
    assert isinstance(done, Finished)
    seen = text(requests_at(model, ("llm:1",))[0].messages[-1])
    assert "Q4" in seen and "advice" in seen


def test_a2ui_cards_render_on_the_basic_catalog():
    from a2ui.core.basic_catalog.v0_9 import BasicCatalog
    from a2ui.utils.renderer_state import validate_payload

    asked = PICK.model_copy(
        update={
            "question_id": "tool:0.0/ask:0",
            "scope": RUN,
            "qualities": ["speed"],
            "scores": {"a": {"speed": "high"}, "b": {"speed": "low"}},
        }
    )
    approval = ApprovalRequest(
        approval_id="tool:0.1/ask:0",
        scope=RUN,
        target_call_id="c",
        tool="publish",
        args={"text": "hi", "n": 2},
        args_hash="h",
    )
    for request in (asked, asked.model_copy(update={"options": []}), approval):
        validate_payload([BasicCatalog()], to_a2ui(request))  # raises when invalid


def test_the_text_renderer_names_a_sub_agents_question_and_the_answer():
    asked = PICK.model_copy(
        update={
            "question_id": "agent:0.1/tool:0.0/ask:0",
            "scope": RUN.model_copy(update={"path": ("agent:0.1", "tool:0.0")}),
        }
    )
    assert "asked by agent:0.1" in render_text(asked).splitlines()[0]
    picked = render_choice(asked, Choice(option_id="b", note="n", answerer="Mi"))
    assert "'B'" in picked and "option b" in picked and "Note: n" in picked
    free = render_choice(asked, Choice(text="neither", answerer="Mi"))
    assert "neither" in free


async def test_the_coding_agent_asks_which_approach_to_take(tmp_path):
    from tests.blocks import FakeSandboxBackend

    approach = {
        "question": "Fix median in place, or switch to statistics.median?",
        "options": [
            {
                "id": "inline",
                "label": "Fix in place",
                "gets": "no new import",
                "gives_up": "more code to keep",
                "recommended": True,
            },
            {
                "id": "stdlib",
                "label": "statistics.median",
                "gets": "less code",
                "gives_up": "a behaviour change for empty input",
            },
        ],
    }
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("c0", ASK_USER, approach)]),
            ("llm:1",): final("Asked first."),
        }
    )
    harness = Harness.from_dir(
        reference_agent("coding") / "agents",
        model=model,
        tools=reference_tools("coding"),
        runtime="langgraph",
        home=tmp_path / "home",
        sandbox=FakeSandboxBackend(tmp_path / "sandboxes"),
    )
    paused = await harness.run("coding", "Make the failing test pass.")
    assert isinstance(paused, Paused)
    [question] = paused.requests
    assert isinstance(question, Question) and question.recommended == "inline"
    done = await harness.resume(
        paused, {question.question_id: Choice(option_id="inline", answerer="Mi")}
    )
    assert isinstance(done, Finished) and done.result.answer == "Asked first."
    assert "Fix in place" in text(requests_at(model, ("llm:1",))[0].messages[-1])


async def test_the_chat_agent_asks_a_clarifying_question(tmp_path):
    model = ScriptedModel(
        {
            ("llm:0",): response(
                calls=[("c0", ASK_USER, {"question": "Which sister do you mean?"})]
            ),
            ("llm:1",): final("Priya lives in Hobart."),
        }
    )
    harness = Harness.from_dir(
        reference_agent("chat") / "agents",
        model=model,
        tools=reference_tools("chat"),
        runtime="langgraph",
        home=tmp_path / "home",
    )
    sam = RunContext(user_id="sam", tenant_id="t")  # memory: {scope: user} needs both
    paused = await harness.run(
        "chat", "Where does my sister live?", thread="c", context=sam
    )
    assert isinstance(paused, Paused)
    [question] = paused.requests
    assert isinstance(question, Question) and question.options == []
    done = await harness.resume(
        paused, {question.question_id: Choice(text="Priya", answerer="Mi")}
    )
    assert isinstance(done, Finished) and done.result.status == "done"
    assert "Priya" in text(requests_at(model, ("llm:1",))[0].messages[-1])
    report = await harness.replay(done.run_id)  # the saved answer, with no pause
    assert report.first_divergence is None and report.live_calls == 0


@tool(risk="write", approval=True)
def publish(text: str) -> str:
    """Publish a text."""
    return "published"


@pytest.mark.parametrize("kind", ["question", "approval"])
async def test_an_answer_delivered_in_one_run_never_answers_the_next(tmp_path, kind):
    """A thread's next run asks at the same ids; the earlier run's delivered
    answers must not settle them (LangGraph keeps deliveries per thread)."""
    if kind == "question":
        call = (ASK_USER, {"question": "Name?"})
        files = lead()
    else:
        call = ("publish", {"text": "plan"})
        files = {"lead": "---\ndescription: Asks\ntools: [publish]\n---\nYou ask.\n"}
    script = {
        ("llm:0",): response(calls=[("c0", *call)]),
        ("llm:1",): final("done"),
    }
    h = blocks_harness(tmp_path, files, ScriptedModel(script), tools=[publish])

    def answer(paused):
        [request] = paused.requests
        if isinstance(request, Question):
            return {request.question_id: Choice(text="Q4", answerer="M")}
        return {request.approval_id: Harness.approve(request, "M")}

    first = await h.run("lead", "Go.", thread="t")
    assert isinstance(first, Paused)
    assert isinstance(await h.resume(first, answer(first)), Finished)
    second = await h.run("lead", "Again.", thread="t")
    assert isinstance(second, Paused)
    assert request_id(second.requests[0]) == request_id(first.requests[0])
    still = await h.resume(second, {})  # nothing answered in this run
    assert isinstance(still, Paused)


async def test_a_final_answer_beside_ask_user_waits_for_the_users_answer(tmp_path):
    """The model asked and answered in one turn: its answer is set aside, and
    the model answers again once it has read the user's choice (F9)."""
    model = ScriptedModel(
        {
            ("llm:0",): response(
                calls=[
                    ("c0", ASK_USER, {"question": "Which day?"}),
                    ("c1", "final_answer", {"answer": "early"}),
                ]
            ),
            ("llm:1",): final("after the choice"),
        }
    )
    h = blocks_harness(tmp_path, lead(), model)
    paused = await h.run("lead", "Plan.", thread="t")
    [question] = paused.requests
    done = await h.resume(
        paused, {question.question_id: Choice(text="Tue", answerer="M")}
    )
    assert isinstance(done, Finished) and done.result.answer == "after the choice"
    seen = text(requests_at(model, ("llm:1",))[0].messages[-1])
    assert "Tue" in seen
