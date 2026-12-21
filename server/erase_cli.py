"""Send an erasure request using the deployment's authenticated admin endpoint."""

import argparse
import asyncio
import getpass
import os
import sys
from urllib.parse import urlsplit

from contract.erasure import ErasureReceipt
from contract.extras import extra_imports

with extra_imports("server"):
    import httpx


async def erase(client: httpx.AsyncClient, identifier: str) -> ErasureReceipt:
    response = await client.post(
        "/erasure", json={"identifier": identifier}, follow_redirects=False
    )
    response.raise_for_status()
    return ErasureReceipt.model_validate_json(response.content)


async def _request(url: str, identifier: str) -> ErasureReceipt:
    token = os.environ.get("HARNESS_ADMIN_TOKEN")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx.AsyncClient(base_url=url, headers=headers, timeout=60) as client:
        return await erase(client, identifier)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True, help="HTTPS deployment origin")
    options = parser.parse_args()
    try:
        url = urlsplit(options.url)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or url.password is not None
            or url.path not in {"", "/"}
            or url.query
            or url.fragment
        ):
            raise ValueError
    except ValueError:
        parser.error("Supply an HTTPS deployment origin without credentials")
    identifier = (
        getpass.getpass("Reader identifier: ")
        if sys.stdin.isatty()
        else sys.stdin.readline().removesuffix("\n")
    )
    if not identifier.strip():
        parser.error("Supply the reader identifier on standard input")
    try:
        receipt = asyncio.run(_request(options.url, identifier))
    except httpx.HTTPStatusError as error:
        print(
            f"Erasure request failed (HTTP {error.response.status_code})",
            file=sys.stderr,
        )
        return 1
    except httpx.HTTPError, ValueError:
        print("Erasure request could not be confirmed", file=sys.stderr)
        return 1
    print(receipt.model_dump_json())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
