"""SB1 (building blocks, #160): every sandbox backend keeps the `SandboxBackend`
promises (F7, ADR 0070).

`DockerSandbox` runs on `docker_sandbox` (skipped locally without Docker, never
in CI); `E2BSandbox` is skipped while `E2B_API_KEY` is unset.
"""

import os

import pytest

from contract.sandbox import SandboxGone
from tests.blocks import docker_name
from tests.support import stub_xfail

DATA = b"line one\n\x00\xff binary tail"
# Leaves the sandbox: fails with no network, whatever the image ships.
REACH_OUT = "python3 -c \"import urllib.request; urllib.request.urlopen('https://example.com', timeout=5)\""


async def keeps_the_promises(backend, new_backend, name):
    box = await backend.create(name)
    assert box.name == name
    echoed = await box.run("echo hello")
    assert (echoed.exit_code, echoed.stdout.strip()) == (0, "hello")
    failed = await box.run("exit 3")
    assert failed.exit_code == 3
    await box.write("/tmp/sb1/data.bin", DATA)
    assert await box.read("/tmp/sb1/data.bin") == DATA
    again = await new_backend().attach(name)  # a new backend object, by name
    assert again.name == name
    assert await again.read("/tmp/sb1/data.bin") == DATA
    assert (await again.run("cat /tmp/sb1/data.bin")).exit_code == 0
    offline = await again.run(REACH_OUT, timeout_s=60)
    assert offline.exit_code != 0  # no network by default
    await backend.delete(name)
    with pytest.raises(SandboxGone):
        await backend.attach(name)
    with pytest.raises(SandboxGone):
        await new_backend().attach(name)
    await backend.delete(name)  # already gone: no error


@stub_xfail("#160")
async def test_SB1_docker_sandbox(docker_sandbox):
    await keeps_the_promises(
        docker_sandbox.backend, docker_sandbox.new_backend, docker_sandbox.name()
    )


@stub_xfail("#160")
async def test_SB1_docker_sandbox_with_network_reaches_out(docker_sandbox):
    name = docker_sandbox.name()
    box = await docker_sandbox.backend.create(name, network=True)
    assert (await box.run(REACH_OUT, timeout_s=60)).exit_code == 0
    await docker_sandbox.backend.delete(name)


@pytest.mark.skipif(not os.environ.get("E2B_API_KEY"), reason="E2B_API_KEY is unset")
@stub_xfail("#160")
async def test_SB1_e2b_sandbox():
    from ports.harness import E2BSandbox

    backend = E2BSandbox()
    name = docker_name("harness-sb1")
    try:
        await keeps_the_promises(backend, E2BSandbox, name)
    finally:
        await backend.delete(name)
