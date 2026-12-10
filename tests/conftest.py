from pathlib import Path

import pytest

from tests.support import (
    CrashSink,
    ExecutionLog,
    FakeService,
    ScriptedModel,
    check_stream,
    run_process,
    stores,
    write_skill,
)


def pytest_collection_modifyitems(items):
    layers = {"spec", "crash", "contract", "arch", "unit", "live"}
    for item in items:
        for part in Path(item.path).parts:
            if part in layers:
                item.add_marker(getattr(pytest.mark, part))


@pytest.fixture
def exec_log(tmp_path):
    return ExecutionLog(tmp_path / "executions.log")


@pytest.fixture
def scripted_model(exec_log):
    return lambda script: ScriptedModel(script, exec_log)


@pytest.fixture
def fake_service(tmp_path):
    return FakeService(tmp_path / "service.sqlite")


@pytest.fixture
def crash_runner(tmp_path):
    def run(mode, **options):
        return run_process(tmp_path, mode, **options)

    return run


@pytest.fixture
def crash_sink():
    return CrashSink


@pytest.fixture
def stream_checker():
    return check_stream


@pytest.fixture
def skill_factory(tmp_path):
    return lambda version="v1", **options: write_skill(tmp_path, version, **options)


@pytest.fixture
def tmp_stores(tmp_path):
    return stores(tmp_path)


@pytest.fixture
def function_model():
    """A Pydantic AI FunctionModel (no network), named like a priced model (P1)."""
    from pydantic_ai.models.function import FunctionModel

    return lambda fn, name="claude-sonnet-4-5": FunctionModel(fn, model_name=name)
