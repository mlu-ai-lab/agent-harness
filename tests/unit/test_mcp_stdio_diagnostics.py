import subprocess
import sys
from textwrap import dedent

from tests.support import FakeCredentials


def test_stdio_failure_logs_metadata_without_subprocess_stderr():
    program = dedent("""
        import asyncio
        import logging
        import sys

        from kernel.context import CredentialsHandle, RunContext
        from kernel.effects import ToolFailure
        from ports.mcp import MCPServer, MCPTools
        from tests.support import FakeCredentials

        logging.basicConfig(level=logging.WARNING)

        async def main():
            server = MCPServer(
                name="noisy-test-server",
                transport="stdio",
                command=[
                    sys.executable,
                    "-c",
                    "import os, sys; "
                    "print('raw child diagnostic', os.environ['TEST_TOKEN'], "
                    "file=sys.stderr); sys.exit(1)",
                ],
                credentials={"TEST_TOKEN": "token"},
            )
            tools = MCPTools([server], FakeCredentials())
            context = RunContext(credentials=CredentialsHandle(ref="user:a"))
            try:
                await tools.pin(server.name, context)
            except ToolFailure as error:
                assert error.kind == "retryable"
            else:
                raise AssertionError("pin unexpectedly succeeded")

        asyncio.run(main())
        """)
    result = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stderr
    logs = result.stdout + result.stderr
    assert FakeCredentials.sentinel("token", "user:a") not in logs
    assert "raw child diagnostic" not in logs
    assert "MCP stdio connect failed for 'noisy-test-server'" in result.stderr
