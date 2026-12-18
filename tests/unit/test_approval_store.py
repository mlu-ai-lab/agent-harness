"""Ticket #5 (C2): the arguments hash, review and the SQLite decision store."""

import re
import sqlite3

import pytest

from contract.approvals import args_hash, review
from contract.sqlite import SQLiteApprovalStore, SQLiteLedgerStore
from kernel.effects import ApprovalRequest, Decision, EffectResult, ToolFailure
from kernel.ids import RunScope

SCOPE = RunScope(thread_id="thréad", run_id="run", path=("agent:0.1", "tool:0.0"))


def decision(digest="a" * 64, **changes):
    values = {"approved": True, "args_hash": digest, "approver": "Mi"}
    return Decision(**(values | changes))


def test_hash_is_full_sha256_hex_and_ignores_key_order_at_every_depth():
    nested = {"b": {"y": [1, {"k": 2, "j": 3}], "x": None}, "a": "é"}
    reordered = {"a": "é", "b": {"x": None, "y": [1, {"j": 3, "k": 2}]}}
    assert re.fullmatch("[0-9a-f]{64}", args_hash("echo", nested))
    assert args_hash("echo", nested) == args_hash("echo", reordered)


def test_hash_binds_tool_name_list_order_and_number_type():
    base = args_hash("echo", {"value": [1, 2]})
    assert args_hash("other", {"value": [1, 2]}) != base
    assert args_hash("echo", {"value": [2, 1]}) != base
    assert args_hash("echo", {"value": 1}) != args_hash("echo", {"value": 1.0})


def test_hash_encodes_non_ascii_as_utf8_not_escapes():
    from hashlib import sha256

    expected = sha256('["echo",{"v":"日本"}]'.encode()).hexdigest()
    assert args_hash("echo", {"v": "日本"}) == expected


@pytest.mark.parametrize(
    "args",
    [
        {"nested": {"deep": [float("nan")]}},
        {"value": object()},
        {"value": "\ud800"},  # a lone surrogate has no UTF-8 encoding
    ],
)
def test_unhashable_arguments_are_invalid_args(args):
    with pytest.raises(ToolFailure) as error:
        args_hash("echo", args)
    assert error.value.kind == "invalid_args"


def test_review_checks_the_hash_before_the_decision():
    request = ApprovalRequest(
        approval_id="tool:0.0/ask:0",
        scope=SCOPE,
        target_call_id="call_0",
        tool="echo",
        args={},
        args_hash=args_hash("echo", {}),
    )
    assert review(request, decision(request.args_hash)) == "approved"
    assert review(request, decision(request.args_hash, approved=False)) == "denied"
    # A denial for other arguments is stale too: the human never saw this call.
    assert review(request, decision(approved=False)) == "stale"


def test_store_round_trips_a_decision_under_its_scope(tmp_path):
    store = SQLiteApprovalStore(tmp_path / "harness.sqlite")
    assert store.get(SCOPE) is None
    recorded = decision(message="ok, go")
    store.put(SCOPE, recorded)
    assert store.get(SCOPE) == recorded
    # Durable: a new process (a new store object) reads the same record.
    assert SQLiteApprovalStore(tmp_path / "harness.sqlite").get(SCOPE) == recorded


@pytest.mark.parametrize(
    "other",
    [
        SCOPE.model_copy(update={"thread_id": "other"}),
        SCOPE.model_copy(update={"run_id": "other"}),
        SCOPE.model_copy(update={"path": ("agent:0.0", "tool:0.0")}),
        SCOPE.model_copy(update={"path": ("tool:0.0",)}),
        SCOPE.model_copy(update={"path": ("agent:0.1",)}),
    ],
)
def test_store_never_answers_another_thread_run_or_path(tmp_path, other):
    store = SQLiteApprovalStore(tmp_path / "harness.sqlite")
    store.put(SCOPE, decision())
    assert store.get(other) is None


def test_store_keeps_the_first_decision_for_a_scope(tmp_path):
    store = SQLiteApprovalStore(tmp_path / "harness.sqlite")
    first = decision(approved=False, message="no")
    store.put(SCOPE, first)
    store.put(SCOPE, decision(approver="someone else"))
    assert store.get(SCOPE) == first


def test_store_shares_the_harness_file_with_the_ledger(tmp_path):
    database = tmp_path / "harness.sqlite"
    ledger, approvals = SQLiteLedgerStore(database), SQLiteApprovalStore(database)
    ledger.start("key")
    ledger.finish("key", EffectResult(effect_id="tool:0.0", value="ok"))
    approvals.put(SCOPE, decision(message=None))
    assert approvals.get(SCOPE) == decision(message=None)
    with sqlite3.connect(database) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        columns = [row[1] for row in db.execute("PRAGMA table_info(approvals)")]
    assert columns == [
        "thread_id",
        "run_id",
        "path",
        "args_hash",
        "approved",
        "approver",
        "message",
        "tenant_id",  # S3 (#176): the thread owner's tenant
        "choice",  # F9 (#132): a question's answer, beside the decisions
    ]
