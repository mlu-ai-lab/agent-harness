"""Load the masking key through the existing deployment secret-store port."""

from asyncio import wait_for

from features.masking import StandInCodes
from ports.secrets import READ_TIMEOUT, SecretStore


async def masking_codes(store: SecretStore, path: str) -> StandInCodes:
    try:
        secret = await wait_for(store.read(path), READ_TIMEOUT)
    except Exception:
        raise ValueError("Could not read the deployment masking key") from None
    return StandInCodes(secret.encode() if secret is not None else b"")
