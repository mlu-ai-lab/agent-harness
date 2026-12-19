"""Report which optional install provides an adapter."""

from collections.abc import Generator
from contextlib import contextmanager


class MissingExtra(ImportError):
    def __init__(self, extra: str):
        self.extra = extra
        super().__init__(f"Install agent-harness[{extra}] to use this adapter.")


@contextmanager
def extra_imports(extra: str) -> Generator[None]:
    try:
        yield
    except ModuleNotFoundError as error:
        raise MissingExtra(extra) from error
