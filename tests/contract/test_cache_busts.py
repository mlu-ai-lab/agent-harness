"""H5 (M3, #222): Harness's cache-bust detection, pinned (P8, ADR 0116).

`cache_bust_check` runs pydantic-ai-harness 0.82's `warn_on_cache_busts` rule over
a run's calls: a collapse is a call that reads back less than the prefix its
provider and model established, by more than 5% of it and at least 2,000 tokens;
it is classified against the provider's retention window. The verdicts below are
the Harness rule's, so a Harness bump that changes them fails here.
"""

import pytest

from kernel.effects import Usage
from ports.harness import CacheCall, cache_bust_check
from tests.support import stub_xfail

pytestmark = stub_xfail("#222")

MODEL = ("anthropic", "claude-sonnet-4-5")


def call(at, read=0, write=0, *, model=MODEL, compacted=False):
    provider, name = model
    usage = Usage(input=10000, output=20, cache_read=read, cache_write=write)
    return CacheCall(
        at=at, usage=usage, provider=provider, model=name, compacted=compacted
    )


STABLE = [call(0, write=8000), call(10, 8000, 1000), call(20, 9000, 500)]


def verdicts(calls, retention_s=300.0):
    return [
        None if v is None else (v.reason, v.warn, v.missed_tokens)
        for v in cache_bust_check(calls, retention_s=retention_s)
    ]


CASES = {
    "stable": (STABLE, 300.0, [None, None, None]),
    "collapse": (
        [*STABLE, call(30, write=9500)],
        300.0,
        [None, None, None, ("unexpected", True, 9500)],
    ),
    "ttl expiry": (
        [*STABLE, call(420, write=9500)],  # 400 s after the last call, over 300 s
        300.0,
        [None, None, None, ("ttl_expired", False, 9500)],
    ),
    "compaction": (
        [*STABLE, call(30, write=4000, compacted=True)],
        300.0,
        [None, None, None, ("compacted", False, 9500)],
    ),
    "unreported": (
        [*STABLE, call(30)],  # no cache reads or writes at all
        300.0,
        [None, None, None, ("unreported", False, 9500)],
    ),
    "unknown retention": (
        [*STABLE, call(30, write=9500)],
        None,
        [None, None, None, ("unknown", True, 9500)],
    ),
    "a small shortfall": (
        [*STABLE, call(30, 8000, 1500)],  # 1,500 missed: under 2,000 tokens
        300.0,
        [None, None, None, None],
    ),
    "warns once until a healthy read": (
        [
            *STABLE,
            call(30, write=9500),  # collapse: warns
            call(40, write=9500),  # the prefix moved again: judged, no new warning
            call(50, 9500, 100),  # a healthy read-back re-arms the alert
            call(60, write=9600),  # so this collapse warns again
        ],
        300.0,
        [
            None,
            None,
            None,
            ("unexpected", True, 9500),
            ("unexpected", False, 9500),
            None,
            ("unexpected", True, 9600),
        ],
    ),
    "another model keeps its own mark": (
        [*STABLE, call(30, write=5000, model=("anthropic", "claude-haiku-4-5"))],
        300.0,
        [None, None, None, None],
    ),
}


@pytest.mark.parametrize("name", list(CASES))
def test_H5_usage_sequences_give_pinned_verdicts(name):
    calls, retention, expected = CASES[name]
    assert verdicts(calls, retention) == expected


def test_H5_the_check_is_pure():
    calls = CASES["warns once until a healthy read"][0]
    assert verdicts(calls) == verdicts(calls)
    assert verdicts(calls[:4]) == CASES["collapse"][2]
