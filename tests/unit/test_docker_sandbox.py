"""DockerSandbox's edges beyond SB1 (#160, ADR 0096), on real Docker; each test
skips without it, as SB1 does."""

import subprocess

import pytest
from pydantic_ai_harness.docker_container import DockerContainerBackend

from contract.sandbox import SandboxGone
from ports.harness import SANDBOX_LABEL, TIMED_OUT
from tests.blocks import SANDBOX_IMAGE


def containers(name):
    listed = subprocess.run(
        ["docker", "ps", "-a", "-q", "--filter", f"label={SANDBOX_LABEL}={name}"],
        capture_output=True,
        text=True,
        check=True,
    )
    return listed.stdout.split()


async def test_delete_removes_a_container_a_kill_left_before_its_rename(
    docker_sandbox,
):
    name = docker_sandbox.name()
    orphan = DockerContainerBackend(  # what create made before the kill
        image=SANDBOX_IMAGE,
        allow_internet_access=False,
        docker_args=["--label", f"{SANDBOX_LABEL}={name}"],
    )
    await orphan.working_dir()
    assert orphan.ref is not None
    docker_sandbox.names.append(orphan.ref.id)  # cleanup, should delete fail
    with pytest.raises(SandboxGone):
        await docker_sandbox.backend.attach(name)  # never renamed: not the sandbox
    await docker_sandbox.backend.create(name)
    assert len(containers(name)) == 2
    await docker_sandbox.backend.delete(name)
    assert containers(name) == []


async def test_a_command_past_its_timeout_is_stopped_and_exits_124(docker_sandbox):
    name = docker_sandbox.name()
    box = await docker_sandbox.backend.create(name)
    result = await box.run("echo started; sleep 30", timeout_s=2)
    assert result.exit_code == TIMED_OUT
    assert "started" in result.stdout and "stopped after 2 seconds" in result.stderr
    assert (await box.run("echo still here")).stdout == "still here\n"


async def test_create_refuses_a_name_in_use_and_leaves_no_container(docker_sandbox):
    name = docker_sandbox.name()
    await docker_sandbox.backend.create(name)
    with pytest.raises(FileExistsError):
        await docker_sandbox.backend.create(name)
    assert len(containers(name)) == 1


async def test_attach_starts_a_stopped_container_with_its_files(docker_sandbox):
    name = docker_sandbox.name()
    box = await docker_sandbox.backend.create(name)
    await box.write("/workspace/kept.txt", b"kept")
    subprocess.run(["docker", "stop", "-t", "0", name], capture_output=True, check=True)
    again = await docker_sandbox.new_backend().attach(name)  # as after a reboot
    assert await again.read("/workspace/kept.txt") == b"kept"


async def test_no_variable_of_the_host_reaches_the_sandbox(docker_sandbox, monkeypatch):
    monkeypatch.setenv("HARNESS_PROBE_SECRET", "sentinel-4242")
    box = await docker_sandbox.backend.create(docker_sandbox.name())
    env = (await box.run("env")).stdout
    assert "sentinel-4242" not in env and "HARNESS_PROBE_SECRET" not in env
