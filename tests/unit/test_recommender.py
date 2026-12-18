"""The recommender reference agent (B2, #158): its seeded data, its tools, and
`just run` on a scripted model. L4 (tests/live) and J2 (the verify skill) drive
it end to end; these pin what they rely on."""

import csv
import json
import re
import shutil
import sqlite3
import subprocess
import sys

import pytest

from agents.cli import main
from tests.blocks import reference_agent, reference_tools
from tests.support import ROOT, ScriptedModel, response, text

FOLDER = ROOT / "examples" / "recommender"
DATA = FOLDER / "data"
GENERATOR = ROOT / "scripts" / "recommender_data.py"
JOURNEY = ROOT / ".claude/skills/verify-agent-harness/scripts/journeys/recommender.json"
CHECKS = json.loads((DATA / "checks.json").read_text())
FILES = [
    "categories.csv",
    "checks.json",
    "interactions.csv",
    "items.csv",
    "users.csv",
]


def tools():
    import examples.recommender.tools as module

    return module


def rows(name):
    with (DATA / f"{name}.csv").open(newline="") as stream:
        return list(csv.DictReader(stream))


def generate(out):
    subprocess.run(
        [sys.executable, str(GENERATOR), "--out", str(out)], check=True, cwd=ROOT
    )
    return {name: (out / name).read_bytes() for name in FILES}


def test_the_generator_is_seeded_and_the_committed_data_is_its_output(tmp_path):
    first, second = generate(tmp_path / "a"), generate(tmp_path / "b")
    assert first == second
    assert first == {name: (DATA / name).read_bytes() for name in FILES}
    assert sorted(p.name for p in DATA.iterdir()) == FILES


def test_the_data_has_users_with_fake_personal_details():
    users = rows("users")
    assert len(users) >= 20
    assert all(u["email"].endswith("@example.com") for u in users)
    assert all(re.fullmatch(r"\+1-202-555-01\d\d", u["phone"]) for u in users)
    assert len({u["email"] for u in users}) == len(users)


def test_checks_describe_the_committed_data():
    items = [row["item_id"] for row in rows("items")]
    seen = {
        row["item_id"] for row in rows("interactions") if row["user_id"] == "user-007"
    }
    assert CHECKS["user"] == "user-007"
    assert CHECKS["items"] == items
    assert CHECKS["seen"] == sorted(seen)
    assert all(re.fullmatch(CHECKS["item_pattern"], i) for i in items)
    assert CHECKS["answer"] == "Outdoor"


def test_the_agent_is_found_where_the_reference_tests_look():
    assert reference_agent("recommender") == FOLDER
    assert {t.name for t in reference_tools("recommender")} == {
        "user_history",
        "unseen_items",
        "catalogue",
        "category_trends",
        "query_data",
    }
    assert all(t.risk == "read" for t in reference_tools("recommender"))


def test_user_history_lists_what_the_user_has_seen():
    history = tools().user_history(CHECKS["user"])
    assert history["user"]["user_id"] == CHECKS["user"]
    assert history["user"]["email"].endswith("@example.com")
    assert sorted(i["item_id"] for i in history["interactions"]) == CHECKS["seen"]
    assert sum(history["categories"].values()) == len(CHECKS["seen"])


def test_user_history_refuses_an_unknown_user():
    with pytest.raises(ValueError, match="no user 'user-999'"):
        tools().user_history("user-999")


def test_unseen_items_are_real_and_new_to_the_user():
    unseen = tools().unseen_items(CHECKS["user"], limit=100)
    ids = [i["item_id"] for i in unseen]
    assert set(ids) == set(CHECKS["items"]) - set(CHECKS["seen"])
    popularity = [i["interactions"] for i in unseen]
    assert popularity == sorted(popularity, reverse=True)
    books = tools().unseen_items(CHECKS["user"], category="Books", limit=2)
    assert len(books) <= 2 and {i["category"] for i in books} == {"Books"}


def test_catalogue_lists_every_item_or_one_category():
    assert [i["item_id"] for i in tools().catalogue()] == CHECKS["items"]
    outdoor = tools().catalogue(category="Outdoor")
    assert outdoor and {i["category"] for i in outdoor} == {"Outdoor"}
    with pytest.raises(ValueError, match="no category 'Toys'"):
        tools().catalogue(category="Toys")


def test_category_trends_answer_the_fixed_question():
    trends = tools().category_trends()
    assert trends["last_month"] == "2026-11"
    assert trends["grew_most"] == CHECKS["answer"]
    growth = {c["category"]: c["change"] for c in trends["categories"]}
    assert max(growth, key=growth.__getitem__) == CHECKS["answer"]


def test_query_data_reads_and_never_writes():
    result = tools().query_data("select count(*) as n from users")
    assert result == {"columns": ["n"], "rows": [[len(rows("users"))]]}
    with pytest.raises(sqlite3.OperationalError):
        tools().query_data("delete from users")
    with pytest.raises(sqlite3.ProgrammingError):
        tools().query_data("select 1; select 2")
    assert len(rows("users")) == len(tools().query_data("select * from users")["rows"])


def recommend_from_candidates(request):
    """The model's last turn: the first three candidates unseen_items returned."""
    picked = re.findall(CHECKS["item_pattern"], text(request.messages[-1]))[:3]
    lines = [f"{item}: popular in a category you like" for item in picked]
    return response(calls=[("c2", "final_answer", {"answer": "\n".join(lines)})])


def test_just_run_recommends_real_new_items_for_the_fixed_user(
    tmp_path, monkeypatch, capsys
):
    copy = tmp_path / "recommender"
    shutil.copytree(FOLDER, copy, ignore=shutil.ignore_patterns("__pycache__"))
    monkeypatch.chdir(copy)
    user = CHECKS["user"]
    model = ScriptedModel(
        {
            ("llm:0",): response(calls=[("c0", "user_history", {"user_id": user})]),
            ("llm:1",): response(
                calls=[("c1", "unseen_items", {"user_id": user, "limit": 5})]
            ),
            ("llm:2",): recommend_from_candidates,
        }
    )
    argv = [
        "recommender",
        f"Recommend 3 items for user {user}.",
        "--tools",
        "examples.recommender.tools",
    ]
    assert main(argv, model=model) == 0
    named = re.findall(CHECKS["item_pattern"], capsys.readouterr().out)
    assert len(named) == 3
    assert set(named) <= set(CHECKS["items"])
    assert not set(named) & set(CHECKS["seen"])


def test_the_journey_recommends_real_new_items_and_answers_the_question():
    journey = json.loads(JOURNEY.read_text())
    recommend, *_, question = journey["turns"]  # between them, large outputs (F5)
    assert CHECKS["user"] in recommend["task"]
    finals = [
        reply
        for reply in recommend["script"].values()
        for call in reply.get("calls", [])
        if call[1] == "final_answer"
    ]
    answer = json.dumps(finals)
    named = set(re.findall(CHECKS["item_pattern"], answer))
    assert named and named <= set(CHECKS["items"]) - set(CHECKS["seen"])
    assert question["task"] == CHECKS["question"]
    assert journey["answer_contains"] == CHECKS["answer"]
    assert journey["crash"] == "after_llm:/llm:1" and journey["crash_turn"] == 0


def test_G6_holds_for_the_recommender():
    from tests.arch.test_examples import problems

    assert problems(FOLDER) == []


async def test_a_requested_report_reaches_the_reports_folder_once_approved(tmp_path):
    from agents.harness import Harness
    from kernel.ports import Finished, Paused
    from tests.blocks import FakeSandboxBackend

    copy = tmp_path / "recommender"
    shutil.copytree(FOLDER, copy, ignore=shutil.ignore_patterns("__pycache__"))
    journey = json.loads(JOURNEY.read_text())
    [turn] = [t for t in journey["turns"] if "report" in t["task"]]
    model = ScriptedModel(
        {
            tuple(path.split("/")): response(calls=[tuple(c) for c in reply["calls"]])
            for path, reply in turn["script"].items()
        }
    )
    harness = Harness.from_dir(
        copy / "agents",
        model=model,
        tools=reference_tools("recommender"),
        runtime="langgraph",
        home=tmp_path / "home",
        sandbox=FakeSandboxBackend(tmp_path / "sandboxes"),
    )
    status = await harness.run("recommender", turn["task"])
    assert isinstance(status, Paused)
    report = copy / "reports" / "report-user-007.md"
    assert not report.exists()  # written only in the workspace copy so far
    [request] = status.requests
    assert "+++ b/report-user-007.md" in str(request.args["patch"])
    done = await harness.resume(
        status, {request.approval_id: Harness.approve(request, "Mi")}
    )
    assert isinstance(done, Finished) and done.result.status == "done"
    [(path, wanted)] = journey["files"].items()
    assert wanted in (copy / path).read_text()


async def test_a_users_stated_tastes_guide_a_later_run(tmp_path):
    """F3 (#164): the recommender's file turns memory on, scoped to the agent, so
    it runs with no run context (L4) and keeps each tenant's tastes apart."""
    from agents.harness import Harness
    from kernel.ports import Finished

    copy = tmp_path / "recommender"
    shutil.copytree(FOLDER, copy, ignore=shutil.ignore_patterns("__pycache__"))
    user = CHECKS["user"]
    taste = f"{user} loves hiking gear."
    runs = [
        (f"{user} says they love hiking gear.", "remember", {"text": taste}),
        (f"Recommend 3 items for {user}.", "recall", {"query": user}),
    ]
    shown = []
    for task, name, args in runs:
        model = ScriptedModel(
            {
                ("llm:0",): response(calls=[("c0", name, args)]),
                ("llm:1",): response(calls=[("c1", "final_answer", {"answer": "Ok."})]),
            }
        )
        harness = Harness.from_dir(
            copy / "agents",
            model=model,
            tools=reference_tools("recommender"),
            home=tmp_path / "home",
        )
        status = await harness.run("recommender", task)  # no run context
        assert isinstance(status, Finished) and status.result.status == "done"
        shown.append(text(model.requests[-1].messages[-1]))
    assert taste in shown[1]
