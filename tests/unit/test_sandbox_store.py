"""The sandbox's name, log and index (#160, F7, ADR 0096), on both backends."""

import re

import pytest

from contract.fence import Fence, StaleFence, fenced
from contract.sandbox import SandboxIndex, sandbox_name
from contract.sqlite import SQLiteSandboxLog
from kernel.ids import RunScope
from ports.postgres import PostgresSandboxLog
from tests.support import postgres_schema

DOCKER_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]+")


@pytest.fixture(params=["sqlite", "postgres"])
def log(request, tmp_path):
    if request.param == "sqlite":
        yield SQLiteSandboxLog(tmp_path / "harness.sqlite")
        return
    with postgres_schema() as url:
        yield PostgresSandboxLog(url)


def scope(path, thread="t", run="r"):
    return RunScope(thread_id=thread, run_id=run, path=path)


def test_the_name_is_a_stable_docker_name_for_one_run():
    name = sandbox_name("thread with spaces/and:colons", "run-1")
    assert DOCKER_NAME.fullmatch(name) and name == name.lower()
    assert name == sandbox_name("thread with spaces/and:colons", "run-1")
    names = {
        sandbox_name(t, r) for t, r in [("a", "b"), ("b", "a"), ("ab", ""), ("a", "")]
    }
    assert len(names) == 4  # neither id can stand in for the other
    assert len(name) <= 63  # also a valid DNS label and E2B metadata value


def test_commands_come_back_in_finish_order_once_per_scope(log):
    log.append(scope(("tool:1.0",)), {"op": "run", "command": "echo two"})
    log.append(scope(("tool:0.0",)), {"op": "run", "command": "echo one"})
    log.append(scope(("tool:1.0",)), {"op": "run", "command": "echo again"})
    log.append(scope(("tool:0.0",), run="other"), {"op": "run", "command": "x"})
    assert log.commands("t", "r") == [
        {"op": "run", "command": "echo two"},
        {"op": "run", "command": "echo one"},
    ]
    assert log.commands("t", "missing") == []


def test_a_stale_execution_cannot_append(log):
    # No acquire ever gave thread t a token, so any fence on it is stale.
    with fenced(Fence(thread_id="t", token=7)), pytest.raises(StaleFence):
        log.append(scope(("tool:0.0",)), {"op": "run", "command": "late"})
    assert log.commands("t", "r") == []


def test_the_index_lists_expired_sandboxes_per_backend(log):
    assert isinstance(log, SandboxIndex)
    log.track("box-a", "Docker", 100.0)
    log.track("box-b", "Docker", 300.0)
    log.track("box-c", "E2B", 100.0)
    assert log.tracked("box-a") == "Docker" and log.tracked("nope") is None
    assert log.expired("Docker", 200.0) == ["box-a"]
    log.track("box-a", "Docker", 400.0)  # a rebuild tracks it again
    assert log.expired("Docker", 200.0) == []
    assert log.expired("Docker", 500.0) == ["box-a", "box-b"]
    log.untrack("box-a")
    log.untrack("box-a")  # already gone: no error
    assert log.tracked("box-a") is None
    assert log.expired("E2B", 500.0) == ["box-c"]


def test_a_tracked_sandbox_is_building_until_built(log):
    assert log.building("box-a") is False  # never tracked
    log.track("box-a", "Docker", 100.0)
    assert log.building("box-a") is True  # a kill here leaves it half-built
    log.built("box-a")
    assert log.building("box-a") is False
    log.track("box-a", "Docker", 400.0)  # a rebuild starts over
    assert log.building("box-a") is True


def test_touch_moves_only_the_expiry(log):
    log.track("box-a", "Docker", 100.0)
    log.built("box-a")
    log.touch("box-a", 500.0)
    assert log.expired("Docker", 200.0) == []
    assert log.building("box-a") is False  # touching never marks it building
    log.touch("nope", 1.0)  # not tracked: no error, nothing tracked
    assert log.tracked("nope") is None
