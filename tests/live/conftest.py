"""Totals what a live run spent, so `just live` reports its cost (ADR 0041)."""

from decimal import Decimal

import pytest

from ports.model import PydanticAIModel

SPENT: list[Decimal | None] = []


@pytest.fixture(autouse=True)
def count_cost(monkeypatch):
    complete = PydanticAIModel.complete

    async def counted(self, request):
        result = await complete(self, request)
        SPENT.append(result.usage.cost_usd)
        return result

    monkeypatch.setattr(PydanticAIModel, "complete", counted)


def pytest_terminal_summary(terminalreporter):
    if not SPENT:
        return
    total = sum((c for c in SPENT if c is not None), Decimal(0))
    unpriced = sum(c is None for c in SPENT)
    terminalreporter.write_line(
        f"live cost: ${total:.6f} over {len(SPENT)} answered model calls"
        + (f" ({unpriced} unpriced)" if unpriced else "")
    )
